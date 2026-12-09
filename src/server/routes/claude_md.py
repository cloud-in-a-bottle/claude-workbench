from typing import Any

import attr
from litestar import Request
from litestar import Response
from litestar import get
from litestar import put

from server.claude_md import StaleVersion
from server.claude_md import load_claude_md
from server.claude_md import save_claude_md
from server.routes.common import JsonDict
from server.routes.common import error
from server.routes.common import json_body


@get("/api/claude-md")
async def get_claude_md() -> JsonDict:
    return attr.asdict(load_claude_md())


@put("/api/claude-md", status_code=200)
async def update_claude_md(request: Request[Any, Any, Any]) -> Response[JsonDict]:
    """Replace ~/.claude/CLAUDE.local.md. `version` is the one the edit was loaded at.

    A 409 means the file changed since then; its body is the current file, so the client can show
    it rather than overwrite it. Running Claude sessions read the file at startup, so a change
    applies to the next session, not the ones already open.
    """
    data = await json_body(request)
    content = data.get("content")
    version = data.get("version")
    if not isinstance(content, str) or not isinstance(version, str):
        return error(400, error="bad_request", message="expected {content: string, version: string}")
    try:
        saved = save_claude_md(content, version)
    except StaleVersion:
        current = load_claude_md()
        return error(
            409,
            error="conflict",
            message="CLAUDE.local.md was changed elsewhere since you opened it",
            current=attr.asdict(current),
        )
    return Response(content=attr.asdict(saved))
