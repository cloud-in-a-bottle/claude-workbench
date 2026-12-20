import json

import attr

from server.config import HOME

# Under $HOME rather than /app: openhost points HOME at the app's persistent data dir, so a panel
# survives an image rebuild the way the terminals beside it do.
SIDE_PANELS_PATH = HOME / ".workbench" / "side-panels.json"


@attr.s(auto_attribs=True, frozen=True)
class SidePanel:
    """A workspace's side-by-side panel: the URL it shows, and how many times it has been shown.

    Server-side, like the terminals, so that Claude can open one from a workspace's shell and so
    that every browser looking at the workspace sees the same panel. A workspace without a record
    has no panel.
    """

    workspace_id: str
    # None shows the panel's own home page.
    url: str | None
    # Bumped on every show, so a page can tell "shown again at the same URL" (the server behind it
    # was restarted, say) from "nothing changed", and bring the panel forward and reload it.
    revision: int

    def to_json(self) -> dict[str, str | int | None]:
        return {"workspace_id": self.workspace_id, "url": self.url, "revision": self.revision}


def _read() -> dict[str, SidePanel]:
    """The saved panels, keyed by workspace id. Malformed contents raise rather than quietly
    forgetting every panel."""
    if not SIDE_PANELS_PATH.exists():
        return {}
    raw = json.loads(SIDE_PANELS_PATH.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"{SIDE_PANELS_PATH} should hold an object keyed by workspace id")
    panels = {}
    for workspace_id, entry in raw.items():
        if not isinstance(entry, dict):
            raise ValueError(f"malformed side panel entry for {workspace_id!r} in {SIDE_PANELS_PATH}")
        url = entry.get("url")
        panels[workspace_id] = SidePanel(
            workspace_id=str(workspace_id),
            url=None if url is None else str(url),
            revision=int(entry.get("revision", 1)),
        )
    return panels


def _write(panels: dict[str, SidePanel]) -> None:
    """Temp file + rename, so an interrupted write can't leave a half-written file behind."""
    SIDE_PANELS_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = SIDE_PANELS_PATH.with_name(SIDE_PANELS_PATH.name + ".tmp")
    body = {wid: {"url": p.url, "revision": p.revision} for wid, p in panels.items()}
    tmp_path.write_text(json.dumps(body, indent=2) + "\n")
    tmp_path.replace(SIDE_PANELS_PATH)


def list_side_panels() -> tuple[SidePanel, ...]:
    return tuple(_read().values())


def side_panel_for(workspace_id: str) -> SidePanel | None:
    return _read().get(workspace_id)


def show_side_panel(workspace_id: str, url: str | None) -> SidePanel:
    """Open a workspace's panel at `url`, or point the one it has there. Each call is a new revision,
    even at the URL already showing."""
    panels = _read()
    previous = panels.get(workspace_id)
    panel = SidePanel(workspace_id=workspace_id, url=url, revision=(previous.revision if previous else 0) + 1)
    panels[workspace_id] = panel
    _write(panels)
    return panel


def close_side_panel(workspace_id: str) -> bool:
    """Forget a workspace's panel. Returns whether there was one."""
    panels = _read()
    if workspace_id not in panels:
        return False
    del panels[workspace_id]
    _write(panels)
    return True
