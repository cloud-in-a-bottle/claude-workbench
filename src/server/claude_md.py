import hashlib
import os

import attr

from server.config import HOME

# The user's half of the global instructions. ~/.claude/CLAUDE.md is a symlink into the image and
# imports this file, so this is the one an app update never replaces. entrypoint.sh creates it.
CLAUDE_LOCAL_MD_PATH = HOME / ".claude" / "CLAUDE.local.md"


@attr.s(auto_attribs=True, frozen=True)
class ClaudeMd:
    content: str
    # A hash of the content the editor was loaded from, so a save can tell whether the file was
    # changed underneath it (eg from a terminal) instead of silently overwriting that change.
    version: str


class StaleVersion(Exception):
    pass


def _version(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def load_claude_md() -> ClaudeMd:
    """A missing file reads as empty: the entrypoint creates it, but an empty file means the same."""
    content = CLAUDE_LOCAL_MD_PATH.read_text() if CLAUDE_LOCAL_MD_PATH.exists() else ""
    return ClaudeMd(content=content, version=_version(content))


def save_claude_md(content: str, base_version: str) -> ClaudeMd:
    """Replace the file, unless it no longer matches the version the edit started from.

    Written via a temp file + rename so an interrupted write can't truncate it. The rename happens
    next to the *resolved* path, so a CLAUDE.local.md that is a symlink (into a dotfiles repo, say)
    is written through rather than replaced by a plain file.
    """
    if load_claude_md().version != base_version:
        raise StaleVersion(f"{CLAUDE_LOCAL_MD_PATH} changed since it was loaded")
    target = CLAUDE_LOCAL_MD_PATH.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(target.name + ".tmp")
    tmp_path.write_text(content)
    if target.exists():
        os.chmod(tmp_path, target.stat().st_mode)
    tmp_path.replace(target)
    return ClaudeMd(content=content, version=_version(content))
