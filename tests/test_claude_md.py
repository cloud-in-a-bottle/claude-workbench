from __future__ import annotations

from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from server import app as srv
from server import claude_md
from server.claude_md import StaleVersion
from server.claude_md import load_claude_md
from server.claude_md import save_claude_md


def _client() -> TestClient[Litestar]:
    return TestClient(app=srv.app)


class TestStore:
    def test_a_missing_file_reads_as_empty(self) -> None:
        assert load_claude_md().content == ""

    def test_a_save_round_trips(self) -> None:
        saved = save_claude_md("- be terse\n", load_claude_md().version)
        assert claude_md.CLAUDE_LOCAL_MD_PATH.read_text() == "- be terse\n"
        assert load_claude_md() == saved

    def test_a_save_from_a_stale_version_is_refused(self) -> None:
        stale = load_claude_md().version
        claude_md.CLAUDE_LOCAL_MD_PATH.parent.mkdir(parents=True, exist_ok=True)
        claude_md.CLAUDE_LOCAL_MD_PATH.write_text("edited in a terminal\n")
        with pytest.raises(StaleVersion):
            save_claude_md("from the settings page\n", stale)
        assert claude_md.CLAUDE_LOCAL_MD_PATH.read_text() == "edited in a terminal\n"

    def test_a_symlinked_file_is_written_through(self, tmp_path: Path) -> None:
        """Someone keeping it in a dotfiles repo shouldn't find the link replaced by a copy."""
        real = tmp_path / "dotfiles" / "CLAUDE.local.md"
        real.parent.mkdir()
        real.write_text("old\n")
        link = claude_md.CLAUDE_LOCAL_MD_PATH
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(real)
        save_claude_md("new\n", load_claude_md().version)
        assert link.is_symlink()
        assert real.read_text() == "new\n"


class TestRoutes:
    def test_get_then_put(self) -> None:
        with _client() as client:
            current = client.get("/api/claude-md").json()
            assert current["content"] == ""
            resp = client.put("/api/claude-md", json={"content": "hi\n", "version": current["version"]})
            assert resp.status_code == 200
            assert resp.json()["content"] == "hi\n"
            assert client.get("/api/claude-md").json() == resp.json()

    def test_a_conflict_returns_the_current_file(self) -> None:
        with _client() as client:
            stale = client.get("/api/claude-md").json()["version"]
            claude_md.CLAUDE_LOCAL_MD_PATH.parent.mkdir(parents=True, exist_ok=True)
            claude_md.CLAUDE_LOCAL_MD_PATH.write_text("theirs\n")
            resp = client.put("/api/claude-md", json={"content": "mine\n", "version": stale})
            assert resp.status_code == 409
            assert resp.json()["current"]["content"] == "theirs\n"

    def test_a_malformed_body_is_rejected(self) -> None:
        with _client() as client:
            assert client.put("/api/claude-md", json={"content": 3}).status_code == 400
