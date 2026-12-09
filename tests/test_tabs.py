from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from server import billing
from server import claude_sessions
from server import tab_store
from server import tabs as tabs_module
from server.projects import workspaces
from server.projects.workspaces import Workspace
from server.signals import survive_hangups
from server.tabs import ServerTab
from server.tabs import _tabs

_EXISTING_SESSION = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


@pytest.fixture(autouse=True)
def clear_tabs() -> Generator[None]:
    _tabs.clear()
    yield
    _tabs.clear()


def _stub_tab_creation(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []

    async def fake_create(**kwargs: Any) -> ServerTab:
        tab = ServerTab(
            id=kwargs.get("tab_id") or f"tab-{len(created)}",
            label=kwargs.get("label") or "test",
            master_fd=-1,
            proc=MagicMock(),
            workspace_id=kwargs.get("workspace_id", ""),
        )
        _tabs[tab.id] = tab
        created.append(kwargs)
        return tab

    async def no_key() -> str:
        return ""

    monkeypatch.setattr(tabs_module, "create_server_tab", fake_create)
    # The real auth lookup, minus the trip to the secrets app: tabs read their billing mode off
    # disk (redirected to a temp home), and that path should stay exercised here.
    monkeypatch.setattr(billing, "get_anthropic_key", no_key)
    return created


def _write_tabs(workbench_home: Path, monkeypatch: pytest.MonkeyPatch, entries: list[dict[str, str]]) -> None:
    path = workbench_home / ".workbench" / "tabs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries))
    monkeypatch.setattr(tab_store, "TABS_PATH", path)


def test_restore_skips_tabs_whose_workspace_is_gone(workbench_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A terminal only means anything inside its workspace, so a deleted workspace takes its tabs
    with it rather than dumping them somewhere arbitrary."""
    live = Workspace(project_id="proj", name="live")
    workspaces.create_workspace_dir(live)
    _write_tabs(
        workbench_home,
        monkeypatch,
        [
            {"id": "a", "label": "claude", "kind": "claude", "cwd": str(live.path), "workspace_id": live.id},
            {"id": "b", "label": "claude", "kind": "claude", "cwd": "/gone", "workspace_id": "proj/deleted"},
            # Written before workspaces existed: no workspace to put it back in.
            {"id": "c", "label": "term 2", "kind": "shell", "cwd": "/tmp"},
        ],
    )
    created = _stub_tab_creation(monkeypatch)

    restored = asyncio.run(tabs_module.restore_tabs())
    assert [t.id for t in restored] == ["a"]
    assert created[0]["workspace_id"] == live.id


def test_restore_falls_back_to_the_workspace_root_when_the_cwd_is_gone(
    workbench_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = Workspace(project_id="proj", name="live")
    workspaces.create_workspace_dir(live)
    _write_tabs(
        workbench_home,
        monkeypatch,
        [
            {
                "id": "a",
                "label": "claude",
                "kind": "claude",
                "cwd": str(live.path / "deleted-subdir"),
                "workspace_id": live.id,
            }
        ],
    )
    created = _stub_tab_creation(monkeypatch)

    asyncio.run(tabs_module.restore_tabs())
    assert created[0]["cwd"] == str(live.path)


def test_first_tab_in_a_workspace_runs_claude_and_the_next_does_not(
    workbench_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace(project_id="proj", name="ws")
    workspaces.create_workspace_dir(workspace)
    created = _stub_tab_creation(monkeypatch)

    first = asyncio.run(tabs_module.new_tab_in_workspace(workspace))
    assert created[0]["kind"] == tab_store.CLAUDE
    assert created[0]["session_id"]
    assert first.workspace_id == workspace.id

    asyncio.run(tabs_module.new_tab_in_workspace(workspace))
    assert created[1]["kind"] == tab_store.SHELL


def test_a_workspace_only_sees_its_own_tabs() -> None:
    _tabs["a"] = ServerTab(id="a", label="x", master_fd=-1, proc=MagicMock(), workspace_id="p/one")
    _tabs["b"] = ServerTab(id="b", label="y", master_fd=-1, proc=MagicMock(), workspace_id="p/two")
    assert [t.id for t in tabs_module.tabs_for_workspace("p/one")] == ["a"]


@pytest.mark.parametrize("pid", [0, 1, -1, MagicMock().pid])
def test_kill_tab_refuses_to_signal_anything_that_is_not_a_tab(pid: object) -> None:
    """pid 1 in the container is tini, which forwards what it gets to the server.

    A stubbed process is the realistic way to get here: `MagicMock().pid` is not an int but coerces
    to 1 through __index__, so `os.kill(tab.proc.pid, SIGHUP)` used to read as `kill 1` and take the
    whole workbench down — which is how running this suite inside the workbench restarted it.
    """
    tab = ServerTab(id="x", label="x", master_fd=-1, proc=MagicMock(pid=pid))
    with pytest.raises(ValueError, match="refusing to signal"):
        tabs_module.kill_tab(tab)


def test_kill_tab_ends_the_shells_children_too(workbench_home: Path) -> None:
    """A tab's shell has children — Claude, a dev server — and they go with it.

    Signalling only the shell left them running with no terminal attached to them.
    """

    async def spawn_then_kill() -> int:
        tab = await tabs_module.create_server_tab(
            command=["bash", "-c", "sleep 300 & sleep 300"],
            cwd=str(workbench_home),
            label="t",
        )
        pgid = os.getpgid(tab.proc.pid)
        os.killpg(pgid, 0)  # the whole tab is alive, in a group of its own
        # Killed inside the loop on purpose: the tab's reader is registered on it.
        tabs_module.kill_tab(tab)
        return pgid

    pgid = asyncio.run(spawn_then_kill())

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    raise AssertionError("the tab's process group outlived kill_tab")


def test_a_tab_past_the_thread_pools_size_still_works(workbench_home: Path) -> None:
    """Readers used to sit in a blocking os.read() on asyncio's default executor.

    That pool holds cpu_count + 4 threads and a parked reader never gives one back, so once that
    many quiet tabs were open every tab after them was dead on arrival: nothing it printed was
    ever read, and nothing typed at it echoed back.
    """
    count = (os.cpu_count() or 1) + 8

    async def fill_the_pool_then_type_at_the_last_tab() -> bytes:
        tabs = [
            await tabs_module.create_server_tab(
                command=["bash", "-c", "sleep 300"],  # silent, so every reader parks and stays parked
                cwd=str(workbench_home),
                label=f"t{i}",
            )
            for i in range(count)
        ]
        await asyncio.sleep(0.5)  # let every reader reach its read before anything has output
        last = tabs[-1]
        os.write(last.master_fd, b"echoed-by-the-tty\n")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and b"echoed-by-the-tty" not in last.output_buf:
            await asyncio.sleep(0.05)
        buf = bytes(last.output_buf)
        for tab in tabs:
            tabs_module.kill_tab(tab)
        return buf

    buf = asyncio.run(fill_the_pool_then_type_at_the_last_tab())
    assert b"echoed-by-the-tty" in buf, f"tab {count} of {count} never read anything back"


def test_a_paste_too_big_for_the_pty_neither_blocks_nor_is_lost(workbench_home: Path) -> None:
    """A pty takes a few KB of input at a time and no more.

    Writing the rest of a large paste straight to the fd parked the event loop until the program
    on the other end read it — every other tab in the workbench frozen behind one slow reader.
    """
    payload = (b"x" * 63 + b"\n") * 4000  # ~256 KB, far past any pty's input buffer

    async def paste_at_a_slow_reader() -> tuple[float, int, int]:
        tab = await tabs_module.create_server_tab(
            # Reads nothing for half a second, so the pty is certainly full when the paste lands.
            command=["bash", "-c", "stty -echo; sleep 0.5; exec cat > /dev/null"],
            cwd=str(workbench_home),
            label="t",
        )
        await asyncio.sleep(0.2)
        started = time.monotonic()
        tabs_module.write_to_tab(tab, payload)
        elapsed = time.monotonic() - started
        held_back = len(tab.input_buf)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and tab.input_buf:
            await asyncio.sleep(0.05)
        left_over = len(tab.input_buf)
        tabs_module.kill_tab(tab)
        return elapsed, held_back, left_over

    elapsed, held_back, left_over = asyncio.run(paste_at_a_slow_reader())
    assert elapsed < 0.2, f"write_to_tab held the event loop for {elapsed:.2f}s"
    assert held_back > 0, "the pty swallowed the whole paste, so this no longer tests anything"
    assert left_over == 0, f"{left_over} bytes of the paste were never delivered"


def test_a_workspace_with_a_conversation_on_disk_rejoins_it(
    workbench_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab list is the fragile half of the state; the transcript is the valuable half.

    Losing the first without the second is the ordinary case (the list only records tabs that were
    live at the last write), and minting a fresh id there strands a real conversation on disk.
    """
    workspace = Workspace(project_id="proj", name="ws")
    workspaces.create_workspace_dir(workspace)
    transcripts = claude_sessions.transcript_dir(workspace.path)
    transcripts.mkdir(parents=True)
    (transcripts / f"{_EXISTING_SESSION}.jsonl").write_text("{}\n")
    created = _stub_tab_creation(monkeypatch)

    asyncio.run(tabs_module.new_tab_in_workspace(workspace))

    assert created[0]["session_id"] == _EXISTING_SESSION
    # Resume leads, so rejoining an existing conversation doesn't print an error first.
    command = created[0]["command"][-1]
    assert command.index("--resume") < command.index("--session-id")


def test_a_workspace_with_no_conversation_starts_a_fresh_one(
    workbench_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = Workspace(project_id="proj", name="ws")
    workspaces.create_workspace_dir(workspace)
    created = _stub_tab_creation(monkeypatch)

    asyncio.run(tabs_module.new_tab_in_workspace(workspace))

    assert created[0]["session_id"] not in ("", _EXISTING_SESSION)
    command = created[0]["command"][-1]
    assert command.index("--session-id") < command.index("--resume")


def test_tabs_can_still_be_hung_up_after_the_server_makes_itself_immune(workbench_home: Path) -> None:
    """survive_hangups() blocks SIGHUP, and a blocked signal survives exec.

    Without the reset in the child, every terminal would inherit that block and kill_tab() could
    never end one again — so the immunity and the reset have to be tested together.
    """
    survive_hangups()

    async def spawn_then_kill() -> int:
        tab = await tabs_module.create_server_tab(
            command=["bash", "-c", "sleep 300 & sleep 300"],
            cwd=str(workbench_home),
            label="t",
        )
        pgid = os.getpgid(tab.proc.pid)
        tabs_module.kill_tab(tab)
        return pgid

    pgid = asyncio.run(spawn_then_kill())

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    raise AssertionError("the tab ignored SIGHUP: the child inherited the server's signal mask")


def test_the_server_catches_hangups_rather_than_masking_them() -> None:
    """A handler, not a mask.

    A signal mask is per-thread, and a process-directed SIGHUP lands on any thread that doesn't
    block it -- masking it in the main thread still let one through to a hypercorn thread that died
    of it. A handler belongs to the process, so it holds whichever thread takes the signal.
    """
    survive_hangups()
    handler = signal.getsignal(signal.SIGHUP)
    assert handler not in (signal.SIG_DFL, signal.SIG_IGN)
    assert callable(handler)


def test_the_replay_buffer_keeps_the_most_recent_output_when_it_overflows(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a reattaching browser wants is the end of the session, not its beginning."""
    monkeypatch.setattr(tabs_module, "_BUF_MAX", 32)
    buf = bytearray()
    for i in range(100):
        tabs_module.record_output(buf, f"line {i}\r\n".encode())
    assert len(buf) == 32
    assert buf.endswith(b"line 99\r\n")


def test_the_replay_buffer_holds_everything_until_it_is_full() -> None:
    buf = bytearray()
    tabs_module.record_output(buf, b"first")
    tabs_module.record_output(buf, b"second")
    assert bytes(buf) == b"firstsecond"


def test_a_replay_under_the_frame_size_is_still_sent_in_one_piece() -> None:
    assert list(tabs_module.replay_frames(b"hello")) == [b"hello"]
    assert list(tabs_module.replay_frames(b"")) == []


def test_a_long_replay_is_split_into_frames_that_reassemble_exactly() -> None:
    """Splitting must not lose or reorder a byte: the buffer is a pty stream, escape codes and all."""
    buf = os.urandom(tabs_module._REPLAY_CHUNK * 2 + 17)
    frames = list(tabs_module.replay_frames(buf))
    assert len(frames) == 3
    assert all(len(f) <= tabs_module._REPLAY_CHUNK for f in frames)
    assert b"".join(frames) == buf


def test_no_terminal_forces_claude_onto_the_classic_renderer(
    workbench_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN outranks the `tui` setting the workbench defaults to fullscreen.

    Asserted on a real spawned tab rather than on the env dict, because what matters is what a
    process started by a tab actually inherits. The workbench's own environment is cleared of it
    first: a test run from inside an older workbench's terminal would otherwise pass it down.
    """
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN", raising=False)

    async def spawn_and_read() -> str:
        tab = await tabs_module.create_server_tab(
            command=["bash", "-c", 'echo "[${CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN-unset}]"'],
            cwd=str(workbench_home),
            label="t",
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and b"]" not in tab.output_buf:
            await asyncio.sleep(0.05)
        # Killed inside the loop for the same reason as the process-group test above.
        tabs_module.kill_tab(tab)
        return bytes(tab.output_buf).decode(errors="replace")

    assert asyncio.run(spawn_and_read()).strip() == "[unset]"


def test_a_caller_can_still_override_the_environment_a_tab_starts_with(workbench_home: Path) -> None:
    async def spawn_and_read() -> str:
        tab = await tabs_module.create_server_tab(
            command=["bash", "-c", "printenv COLORTERM"],
            cwd=str(workbench_home),
            label="t",
            env={"COLORTERM": "caller-wins"},
        )
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not tab.output_buf:
            await asyncio.sleep(0.05)
        tabs_module.kill_tab(tab)
        return bytes(tab.output_buf).decode(errors="replace")

    assert asyncio.run(spawn_and_read()).strip() == "caller-wins"


class _FakeTerminalSocket:
    """Just enough of a litestar WebSocket for handle_terminal_ws: the client sends its resize, then
    each send is handed to `on_send`, which can raise (a dropped client) or hang (a stalled one)."""

    def __init__(self, tab_id: str, on_send: Any) -> None:
        self.query_params = {"tab": tab_id}
        self._on_send = on_send
        self._first = True

    async def accept(self) -> None:
        pass

    async def send_data(self, data: bytes, mode: str = "text") -> None:
        await self._on_send(data)

    async def receive_data(self, mode: str = "text") -> bytes:
        if self._first:
            self._first = False
            return b"\x01" + json.dumps({"type": "resize", "rows": 24, "cols": 80}).encode()
        await asyncio.Event().wait()  # the client never types
        raise AssertionError("unreachable")


def _tab_with_output() -> ServerTab:
    r, w = os.pipe()
    os.close(w)
    tab = ServerTab(id="replaying", label="t", master_fd=r, proc=MagicMock())
    tab.output_buf.extend(b"x" * (tabs_module._REPLAY_CHUNK * 3))
    _tabs[tab.id] = tab
    return tab


def test_a_client_that_drops_mid_replay_leaves_the_tab_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lock used to be taken before the try that releases it, with the replay in between.

    A phone that switched apps halfway through a replay made the send raise, and the tab stayed
    locked with nobody attached: every later visit was told it was open in another browser tab,
    and a kick timed out waiting for a lock no one would ever release.
    """
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    tab = _tab_with_output()

    async def drop(data: bytes) -> None:
        raise ConnectionError("client went away")

    async def connect_and_drop() -> None:
        await tabs_module.handle_terminal_ws(_FakeTerminalSocket(tab.id, drop))  # type: ignore[arg-type]

    try:
        asyncio.run(connect_and_drop())
        assert not tab.lock.locked()
        assert not tab.connected
    finally:
        os.close(tab.master_fd)


def test_a_kick_cuts_off_a_client_that_stalled_mid_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    """A connection that stops reading -- a phone gone to sleep -- leaves a send waiting forever,
    and the replay has to give way to a kick like anything else does."""
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    tab = _tab_with_output()

    async def stall(data: bytes) -> None:
        await asyncio.Event().wait()

    async def connect_stall_then_kick() -> None:
        handler = asyncio.create_task(
            tabs_module.handle_terminal_ws(_FakeTerminalSocket(tab.id, stall))  # type: ignore[arg-type]
        )
        while not tab.connected:
            await asyncio.sleep(0.01)
        await asyncio.wait_for(tabs_module.kick_tab(tab), timeout=2)
        await asyncio.wait_for(handler, timeout=2)

    try:
        asyncio.run(connect_stall_then_kick())
        assert not tab.lock.locked()
    finally:
        os.close(tab.master_fd)


class _SilentClientSocket(_FakeTerminalSocket):
    """A pane that named itself (and so promised to ping), then went silent: the network died
    under it without a close ever arriving. Its sends go nowhere."""

    def __init__(self, tab_id: str, client_id: str) -> None:
        async def swallow(data: bytes) -> None:
            pass

        super().__init__(tab_id, swallow)
        self.query_params = {"tab": tab_id, "client": client_id}


def test_a_silent_client_is_cut_off_so_the_tab_is_free_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """On plane wifi a connection dies without closing. Without a timeout the dead one held the tab
    until TCP gave up, minutes later, and every reconnect meanwhile was told the tab was busy."""
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    monkeypatch.setattr(tabs_module, "_CLIENT_SILENCE_TIMEOUT", 0.1)
    tab = _tab_with_output()
    try:
        asyncio.run(asyncio.wait_for(tabs_module.handle_terminal_ws(_SilentClientSocket(tab.id, "pane-1")), timeout=2))  # type: ignore[arg-type]
        assert not tab.lock.locked()
        assert tab.client_id == ""
    finally:
        os.close(tab.master_fd)


def test_the_same_pane_reconnecting_takes_its_tab_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """Before the server notices the old connection is dead, the pane it belonged to is back: it
    gets the tab, rather than being told the tab is open in another browser."""
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    tab = _tab_with_output()
    sent: list[bytes] = []

    async def record(data: bytes) -> None:
        sent.append(data)

    async def drop_then_return() -> None:
        old = asyncio.create_task(tabs_module.handle_terminal_ws(_SilentClientSocket(tab.id, "pane-1")))  # type: ignore[arg-type]
        while not tab.connected:
            await asyncio.sleep(0.01)
        new = _FakeTerminalSocket(tab.id, record)
        new.query_params = {"tab": tab.id, "client": "pane-1"}
        task = asyncio.create_task(tabs_module.handle_terminal_ws(new))  # type: ignore[arg-type]
        await asyncio.wait_for(old, timeout=2)
        while not sent:
            await asyncio.sleep(0.01)
        assert tab.connected
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    try:
        asyncio.run(drop_then_return())
        assert not any(b'"busy"' in d or b'"kicked"' in d for d in sent)
    finally:
        os.close(tab.master_fd)


def test_another_pane_is_still_told_the_tab_is_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    tab = _tab_with_output()
    sent: list[bytes] = []

    async def record(data: bytes) -> None:
        sent.append(data)

    async def two_panes() -> None:
        first = asyncio.create_task(tabs_module.handle_terminal_ws(_SilentClientSocket(tab.id, "pane-1")))  # type: ignore[arg-type]
        while not tab.connected:
            await asyncio.sleep(0.01)
        other = _FakeTerminalSocket(tab.id, record)
        other.query_params = {"tab": tab.id, "client": "pane-2"}
        await asyncio.wait_for(tabs_module.handle_terminal_ws(other), timeout=2)  # type: ignore[arg-type]
        assert tab.client_id == "pane-1"
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)

    try:
        asyncio.run(two_panes())
        assert any(b'"busy"' in d for d in sent)
    finally:
        os.close(tab.master_fd)


def test_a_ping_is_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    tab = _tab_with_output()
    sent: list[bytes] = []

    async def record(data: bytes) -> None:
        sent.append(data)

    class PingingSocket(_FakeTerminalSocket):
        def __init__(self) -> None:
            super().__init__(tab.id, record)
            self._msgs = [b"\x01" + json.dumps({"type": "ping"}).encode()]

        async def receive_data(self, mode: str = "text") -> bytes:
            if not self._first and self._msgs:
                return self._msgs.pop()
            return await super().receive_data(mode)

    async def ping_and_wait() -> None:
        task = asyncio.create_task(tabs_module.handle_terminal_ws(PingingSocket()))  # type: ignore[arg-type]
        while tabs_module._PONG_MSG not in sent:
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    try:
        asyncio.run(asyncio.wait_for(ping_and_wait(), timeout=2))
    finally:
        os.close(tab.master_fd)


def _replay_tab(output: bytes, trimmed: int = 0) -> ServerTab:
    tab = ServerTab(id="resuming", label="t", master_fd=-1, proc=MagicMock())
    tab.output_buf.extend(output)
    tab.output_trimmed = trimmed
    return tab


def test_a_reconnecting_pane_gets_only_what_it_missed() -> None:
    """A phone whose screen went off reconnects on waking. It used to be sent the whole buffer --
    megabytes of a Claude session's redraws -- and watch it all replay from the top."""
    tab = _replay_tab(b"0123456789", trimmed=100)
    assert tabs_module.replay_from(tab, tab.stream_id, 104) == (b"456789", 104, True)
    assert tabs_module.replay_from(tab, tab.stream_id, 110) == (b"", 110, True)


def test_a_pane_the_buffer_cannot_resume_gets_everything() -> None:
    tab = _replay_tab(b"0123456789", trimmed=100)
    everything = (b"0123456789", 100, False)
    assert tabs_module.replay_from(tab, "", None) == everything  # a new pane
    assert tabs_module.replay_from(tab, "other-run", 104) == everything  # the server restarted
    assert tabs_module.replay_from(tab, tab.stream_id, 99) == everything  # trimmed off already
    assert tabs_module.replay_from(tab, tab.stream_id, 111) == everything  # ahead of the tab?


def test_trimming_the_buffer_keeps_count_of_what_went() -> None:
    buf = bytearray(b"x" * tabs_module._BUF_MAX)
    assert tabs_module.record_output(buf, b"abc") == 3
    assert tabs_module.record_output(bytearray(), b"abc") == 0


def test_the_replay_is_announced_before_any_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tabs_module, "set_winsize", lambda *a: None)
    tab = _tab_with_output()
    sent: list[bytes] = []

    async def record(data: bytes) -> None:
        sent.append(data)

    async def attach() -> None:
        sock = _FakeTerminalSocket(tab.id, record)
        sock.query_params = {"tab": tab.id, "stream": tab.stream_id, "since": str(len(tab.output_buf) - 5)}
        task = asyncio.create_task(tabs_module.handle_terminal_ws(sock))  # type: ignore[arg-type]
        while len(sent) < 2:
            await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    try:
        asyncio.run(asyncio.wait_for(attach(), timeout=2))
        header = json.loads(sent[0][1:])
        assert header["type"] == "replay" and header["resume"] is True
        assert sent[1] == b"\x00xxxxx"
    finally:
        os.close(tab.master_fd)
