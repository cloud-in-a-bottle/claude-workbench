from __future__ import annotations

import json
from pathlib import Path

import pytest
from litestar import Litestar
from litestar.testing import TestClient

from server import app as srv
from server import side_panel
from server.projects import archive_store
from server.projects import workspaces
from server.projects.workspaces import Workspace


def _client() -> TestClient[Litestar]:
    return TestClient(app=srv.app)


@pytest.fixture
def ws(workbench_home: Path) -> Workspace:
    workspace = Workspace(project_id="r", name="ws")
    workspaces.create_workspace_dir(workspace)
    return workspace


# ── persistence ────────────────────────────────────────────────────────────────


def test_nothing_open_by_default(workbench_home: Path) -> None:
    assert side_panel.list_side_panels() == ()
    assert side_panel.side_panel_for("r/ws") is None


def test_show_then_close_round_trips(workbench_home: Path) -> None:
    shown = side_panel.show_side_panel("r/ws", "/absproxy/5173/")
    assert shown == side_panel.SidePanel(workspace_id="r/ws", url="/absproxy/5173/", revision=1)
    assert side_panel.list_side_panels() == (shown,)
    assert (workbench_home / ".workbench" / "side-panels.json").exists()

    assert side_panel.close_side_panel("r/ws") is True
    assert side_panel.list_side_panels() == ()
    assert side_panel.close_side_panel("r/ws") is False


def test_each_show_is_a_new_revision_even_at_the_same_url(workbench_home: Path) -> None:
    """A page tells "shown again" from "unchanged" by the revision, so a repeat must bump it."""
    first = side_panel.show_side_panel("r/ws", "/proxy/8000/")
    again = side_panel.show_side_panel("r/ws", "/proxy/8000/")
    assert again.revision == first.revision + 1
    assert side_panel.show_side_panel("r/ws", None).revision == 3


def test_panels_are_per_workspace(workbench_home: Path) -> None:
    side_panel.show_side_panel("r/a", "/proxy/1/")
    side_panel.show_side_panel("r/b", "/proxy/2/")
    assert {p.workspace_id: p.url for p in side_panel.list_side_panels()} == {"r/a": "/proxy/1/", "r/b": "/proxy/2/"}
    side_panel.close_side_panel("r/a")
    assert [p.workspace_id for p in side_panel.list_side_panels()] == ["r/b"]


def test_save_leaves_no_temp_file_behind(workbench_home: Path) -> None:
    side_panel.show_side_panel("r/ws", None)
    assert [p.name for p in (workbench_home / ".workbench").iterdir()] == ["side-panels.json"]


def test_malformed_file_raises(workbench_home: Path) -> None:
    """Loud beats quietly forgetting every open panel."""
    path = workbench_home / ".workbench" / "side-panels.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    with pytest.raises(json.JSONDecodeError):
        side_panel.list_side_panels()
    path.write_text("[]")
    with pytest.raises(ValueError):
        side_panel.list_side_panels()


# ── HTTP API ───────────────────────────────────────────────────────────────────


def test_listing_starts_empty(workbench_home: Path) -> None:
    resp = _client().get("/api/side-panel")
    assert resp.status_code == 200
    assert resp.json() == {"panels": []}


def test_show_opens_and_the_listing_reports_it(ws: Workspace) -> None:
    client = _client()
    resp = client.post("/api/side-panel", json={"workspace_id": "r/ws", "url": "/absproxy/5173/"})
    assert resp.status_code == 200
    assert resp.json() == {"workspace_id": "r/ws", "url": "/absproxy/5173/", "revision": 1}
    assert client.get("/api/side-panel").json() == {
        "panels": [{"workspace_id": "r/ws", "url": "/absproxy/5173/", "revision": 1}]
    }


def test_show_without_a_url_opens_the_home_page(ws: Workspace) -> None:
    resp = _client().post("/api/side-panel", json={"workspace_id": "r/ws"})
    assert resp.status_code == 200
    assert resp.json()["url"] is None
    resp = _client().post("/api/side-panel", json={"workspace_id": "r/ws", "url": None})
    assert resp.json() == {"workspace_id": "r/ws", "url": None, "revision": 2}


def test_close_forgets_the_panel(ws: Workspace) -> None:
    client = _client()
    client.post("/api/side-panel", json={"workspace_id": "r/ws", "url": "/proxy/8000/"})
    resp = client.delete("/api/side-panel/r/ws")
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "closed": True}
    assert client.get("/api/side-panel").json() == {"panels": []}
    assert client.delete("/api/side-panel/r/ws").json() == {"ok": True, "closed": False}


@pytest.mark.parametrize("url", ["javascript:alert(1)", "//evil.example/", "localhost:3000", 7, ""])
def test_a_url_that_is_not_a_path_or_http_is_400(ws: Workspace, url: object) -> None:
    client = _client()
    client.post("/api/side-panel", json={"workspace_id": "r/ws", "url": "/proxy/8000/"})
    assert client.post("/api/side-panel", json={"workspace_id": "r/ws", "url": url}).status_code == 400
    assert side_panel.side_panel_for("r/ws") == side_panel.SidePanel("r/ws", "/proxy/8000/", 1)


def test_show_needs_a_workspace_that_exists(workbench_home: Path) -> None:
    client = _client()
    assert client.post("/api/side-panel", json={"url": "/proxy/8000/"}).status_code == 400
    assert client.post("/api/side-panel", json={"workspace_id": "r/../etc", "url": "/proxy/1/"}).status_code == 400
    assert client.post("/api/side-panel", json={"workspace_id": "r/nope", "url": "/proxy/1/"}).status_code == 404
    assert side_panel.list_side_panels() == ()


def test_show_refuses_an_archived_workspace(ws: Workspace) -> None:
    archive_store.put_archived(ws.id, ())
    resp = _client().post("/api/side-panel", json={"workspace_id": "r/ws", "url": "/proxy/1/"})
    assert resp.status_code == 409
    assert side_panel.list_side_panels() == ()


def test_close_rejects_an_unsafe_id(workbench_home: Path) -> None:
    assert _client().delete("/api/side-panel/r/%2E%2E").status_code == 400


def test_deleting_a_workspace_closes_its_panel(ws: Workspace) -> None:
    """A workspace made later under the same name must not inherit a panel pointed at a server
    that belonged to the old one."""
    client = _client()
    client.post("/api/side-panel", json={"workspace_id": "r/ws", "url": "/proxy/8000/"})
    assert client.delete("/api/workspaces/r/ws").status_code == 200
    assert client.get("/api/side-panel").json() == {"panels": []}


def test_index_no_longer_carries_a_global_panel(workbench_home: Path) -> None:
    body = _client().get("/").text
    assert "side_panel" not in body
