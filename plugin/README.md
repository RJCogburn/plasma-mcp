# plasma-mcp (Claude Code plugin)

Adds the [plasma-mcp](https://github.com/RJCogburn/plasma-mcp) MCP server to Claude Code.
It lets Claude see and control a KDE Plasma 6 or GNOME desktop (settings, themes, windows,
apps, shortcuts, panels, clipboard, notifications, media, power and live events) through the
desktop's own interfaces, with dry runs and undo.

Requires Linux with KDE Plasma 6 or GNOME 45+, and [uv](https://docs.astral.sh/uv/) on your
PATH (the server runs with `uvx plasma-mcp`).

```text
/plugin marketplace add RJCogburn/plasma-mcp
/plugin install plasma-mcp@plasma-mcp
```

If you added the server by hand before (`claude mcp add plasma ...`), remove that entry so
it doesn't run twice. Permissions, the GNOME extension and everything else are documented in
the main [README](https://github.com/RJCogburn/plasma-mcp#readme).
