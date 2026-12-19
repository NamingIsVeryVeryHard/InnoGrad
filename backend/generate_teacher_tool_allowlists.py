"""Regenerate the standalone DSH allowlist from the public teacher MCP catalog."""

import json
from pathlib import Path

from app.harness.contracts import tool_names
from app.teacher_agent.mcp_tools import PUBLIC_TOOLS

BACKEND = Path(__file__).resolve().parent
TARGET = BACKEND.parent / "tools/dsh-teacher/teacher-tools.json"


if __name__ == "__main__":
    names = sorted(tool_names(PUBLIC_TOOLS))
    TARGET.write_text(json.dumps(names, indent=2) + "\n", encoding="utf-8")
