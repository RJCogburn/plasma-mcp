"""Tests run against the KDE backend unless they switch explicitly (the desktop is picked
at import time, and CI has no desktop session)."""
import os

os.environ["PLASMA_MCP_DESKTOP"] = "kde"
