"""Module entrypoint for `python -m slack_mcp`."""

from __future__ import annotations

import sys

from slack_mcp.cli import main

if __name__ == "__main__":
    sys.exit(main())
