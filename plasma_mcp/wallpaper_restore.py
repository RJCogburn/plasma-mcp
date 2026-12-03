"""Undo helper for KDE wallpaper changes (run by snapshots.restore):

    python -m plasma_mcp.wallpaper_restore '[{"id": 1, "screen": 0, "plugin": ..., "config": {...}}]'

Puts each desktop's previous wallpaper plugin and its settings back through plasmashell.
`reset_fill`: the change set a fill mode the old settings didn't have -> back to the default
(crop; plasmashell scripting can't delete a key)."""
from __future__ import annotations

import json
import sys

from . import shell

RESTORE_JS = """
ARGS.desks.forEach(function (o) {
  var d = null, ds = desktops();
  for (var i = 0; i < ds.length; i++) if (ds[i].id == o.id) d = ds[i];
  if (!d) for (var j = 0; j < ds.length; j++) if (ds[j].screen == o.screen) d = ds[j];
  if (!d) return;
  d.wallpaperPlugin = o.plugin;
  d.currentConfigGroup = ["Wallpaper", o.plugin, "General"];
  for (var k in o.config) d.writeConfig(k, o.config[k]);
  if (o.reset_fill && o.plugin == "org.kde.image" && !("FillMode" in o.config)) d.writeConfig("FillMode", 2);
});
out(true);
"""


def main(desks: list[dict]) -> None:
    shell.run_sync(RESTORE_JS, desks=desks)


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
