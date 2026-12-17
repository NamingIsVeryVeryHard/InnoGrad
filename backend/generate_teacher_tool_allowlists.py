"""Regenerate the standalone DSH allowlist. Pi reads the live catalog at launch."""

import json
import re
from pathlib import Path

from app.teacher_agent.mcp_tools import TOOL_NAMES

BACKEND = Path(__file__).resolve().parent
TARGET = BACKEND.parent / "tools/dsh-teacher/patch.mjs"


if __name__ == "__main__":
    names = json.dumps(sorted(TOOL_NAMES), indent=2)
    source = TARGET.read_text(encoding="utf-8")
    updated, count = re.subn(r"const teacherToolNames = \[.*?\];", lambda _: f"const teacherToolNames = {names};",
                             source, flags=re.DOTALL)
    if count != 1:
        raise ValueError(f"Expected one teacher allowlist in {TARGET}")
    if updated != source:
        TARGET.write_text(updated, encoding="utf-8")
