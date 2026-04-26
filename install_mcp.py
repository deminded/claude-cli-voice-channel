#!/usr/bin/env python3
"""Adds the voice-channel-plugin entry to ~/.mcp.json idempotently.

Safe to run multiple times. Backs up the existing file before writing.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

MCP_PATH = Path.home() / ".mcp.json"
PLUGIN_DIR = Path("/home/claude-user/voice-channel-plugin")
ENTRY_KEY = "voice"
ENTRY = {
    "command": str(PLUGIN_DIR / ".venv" / "bin" / "python"),
    "args": [str(PLUGIN_DIR / "server.py")],
}


def main() -> int:
    if not MCP_PATH.exists():
        config = {"mcpServers": {}}
    else:
        config = json.loads(MCP_PATH.read_text(encoding="utf-8"))

    servers = config.setdefault("mcpServers", {})
    existing = servers.get(ENTRY_KEY)
    if existing == ENTRY:
        print(f"[install_mcp] '{ENTRY_KEY}' already present and identical — no changes.")
        return 0

    if existing is not None:
        print(f"[install_mcp] '{ENTRY_KEY}' already present but different — overwriting:")
        print(f"  was: {json.dumps(existing, ensure_ascii=False)}")

    backup = MCP_PATH.with_suffix(".json.bak")
    if MCP_PATH.exists():
        shutil.copy2(MCP_PATH, backup)
        print(f"[install_mcp] backup at {backup}")

    servers[ENTRY_KEY] = ENTRY
    tmp = MCP_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, MCP_PATH)
    print(f"[install_mcp] '{ENTRY_KEY}' installed in {MCP_PATH}")
    print("[install_mcp] restart Claude Code session for changes to take effect.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
