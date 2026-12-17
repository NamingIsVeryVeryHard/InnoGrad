import json
import re
from pathlib import Path

import pytest

from app.teacher_agent.mcp_tools import TOOL_NAMES

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("path", [
    "backend/skills/teacher-query-planner/extensions/teacher-query-planner.ts",
    "tools/dsh-teacher/patch.mjs",
])
def test_standalone_teacher_tool_allowlist_matches_registry(path):
    source = (ROOT / path).read_text(encoding="utf-8")
    blocks = re.findall(r"const teacherToolNames = (\[.*?\]);", source, re.DOTALL)
    assert len(blocks) == 1
    assert json.loads(blocks[0]) == sorted(TOOL_NAMES), "Run python backend/generate_teacher_tool_allowlists.py"
