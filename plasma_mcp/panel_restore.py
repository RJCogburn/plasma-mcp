"""Undo helper: re-apply panel settings captured live when a layout snapshot was taken.

plasmashell writes panel view settings (height, alignment, hiding, length mode, ...) to
plasmashellrc about 10 s after a change, so a snapshot's file copy can miss recent ones.
Snapshots therefore also record each panel's live settings, and undo runs
`python -m plasma_mcp.panel_restore '<json>'` after restarting plasmashell.
"""
from __future__ import annotations

import json
import sys
import time

from . import shell

# list_panels field -> scripting property; location first (it resets the form factor)
PROPS = [("location", "location"), ("height", "height"), ("alignment", "alignment"),
         ("hiding", "hiding"), ("length_mode", "lengthMode"), ("floating", "floating")]

CAPTURE_JS = "out(panels().map(panelInfo));"

APPLY_JS = """
var missing = [];
ARGS.panels.forEach(function (s) {
  var p = panelById(s.id);
  if (!p) { missing.push(s.id); return; }
  ARGS.props.forEach(function (kv) { if (s[kv[0]] !== undefined && p[kv[1]] !== s[kv[0]]) p[kv[1]] = s[kv[0]]; });
});
out({missing: missing});
"""


def capture() -> list[dict]:
    """Live settings of every panel, or [] if plasmashell isn't reachable."""
    try:
        return [{k: p[k] for k in ["id"] + [a for a, _ in PROPS]}
                for p in shell.run_sync(CAPTURE_JS) or []]
    except (shell.ShellError, OSError, ValueError, KeyError, TimeoutError):
        return []


def command(saved: list[dict]) -> list[str]:
    return [sys.executable, "-m", "plasma_mcp.panel_restore", json.dumps(saved)]


def apply(saved: list[dict], timeout: float = 30) -> list[int]:
    """Apply `saved`, retrying while plasmashell (re)creates its panels. Returns ids that
    never appeared (panels the snapshot had but the restored layout doesn't)."""
    deadline = time.monotonic() + timeout
    missing: list[int] = [p["id"] for p in saved]
    while time.monotonic() < deadline:
        try:
            missing = shell.run_sync(APPLY_JS, panels=saved, props=PROPS)["missing"]
            if not missing:
                return []
        except Exception:
            pass  # plasmashell still starting
        time.sleep(0.5)
    return missing


if __name__ == "__main__":
    sys.exit(1 if apply(json.loads(sys.argv[1])) else 0)
