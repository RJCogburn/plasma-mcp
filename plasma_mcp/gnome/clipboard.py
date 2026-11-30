"""GNOME clipboard through the Shell extension. Reads need the 'private' tier here AND in
the extension (it reads the same ~/.config/plasma-mcp.toml). GNOME keeps no clipboard
history, so there's no clipboard_history tool on GNOME."""
from __future__ import annotations

from .. import policy
from ..tools.clipboard import MAX_CHARS, clip
from . import shellext


async def get_clipboard(max_chars: int = 10_000) -> dict:
    policy.require("private")
    return clip(await shellext.call("GetClipboard") or "", max_chars)


async def set_clipboard(text: str, dry_run: bool = True) -> str:
    policy.require("write")
    if not text:
        raise ValueError("text is empty (clearing the clipboard isn't supported)")
    if len(text) > MAX_CHARS:
        raise ValueError(f"text is longer than {MAX_CHARS} characters")
    preview = text if len(text) <= 200 else text[:200] + f"... ({len(text)} chars)"
    if dry_run:
        return (f"[dry run] would put {preview!r} on the clipboard, replacing what's there "
                "(GNOME keeps no clipboard history, so the old contents are gone). "
                "Call again with dry_run=false.")
    await shellext.call("SetClipboard", "s", [text])
    return f"clipboard set to {preview!r}"
