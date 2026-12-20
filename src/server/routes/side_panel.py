from typing import Any

from litestar import Request
from litestar import Response
from litestar import delete
from litestar import get
from litestar import post
from litestar.params import FromPath

from server import side_panel
from server.projects.archive_store import is_archived
from server.projects.workspaces import parse_workspace_id
from server.routes.common import JsonDict
from server.routes.common import error
from server.routes.common import json_body


def is_panel_url(value: object) -> bool:
    # Anything else in an iframe's src -- `javascript:` above all -- has no business there.
    if not isinstance(value, str):
        return False
    return (value.startswith("/") and not value.startswith("//")) or value.startswith(("http://", "https://"))


@get("/api/side-panel", sync_to_thread=False)
def list_side_panels() -> JsonDict:
    """Every workspace with a side panel open, and what each shows. Open pages poll this."""
    return {"panels": [p.to_json() for p in side_panel.list_side_panels()]}


@post("/api/side-panel", status_code=200)
async def show_side_panel(request: Request[Any, Any, Any]) -> Response[JsonDict]:
    """Show `url` in a workspace's side panel, opening the panel if the workspace has none.

    `url` is null for the panel's home page, a path on this origin (eg `/absproxy/5173/`), or an
    http(s) URL. Open pages pick the change up within a few seconds and bring the panel forward --
    on a repeat of the URL already showing too, which is how a restarted server gets reloaded.
    """
    data = await json_body(request)
    workspace = parse_workspace_id(str(data.get("workspace_id") or ""))
    if workspace is None:
        return error(400, error="bad_request", message="workspace_id is required, as <project>/<workspace>")
    if not workspace.path.is_dir():
        return error(404, error="not_found", message=f"no workspace {workspace.id}")
    if is_archived(workspace.id):
        return error(409, error="archived", message=f"{workspace.id} is archived; unarchive it first")
    url = data.get("url")
    if url is not None and not is_panel_url(url):
        return error(
            400,
            error="bad_request",
            message=f"url must be null, a path starting with /, or an http(s) URL; got {url!r}",
        )
    return Response(content=side_panel.show_side_panel(workspace.id, url).to_json())


@delete("/api/side-panel/{project_id:str}/{name:str}", status_code=200, sync_to_thread=False)
def close_side_panel(project_id: FromPath[str], name: FromPath[str]) -> Response[JsonDict]:
    workspace = parse_workspace_id(f"{project_id}/{name}")
    if workspace is None:
        return error(400, error="bad_request", message="invalid workspace id")
    return Response(content={"ok": True, "closed": side_panel.close_side_panel(workspace.id)})
