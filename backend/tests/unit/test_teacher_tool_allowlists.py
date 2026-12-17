import json
import re
from pathlib import Path

from app.teacher_agent.mcp_tools import TOOLS, TOOL_NAMES

ROOT = Path(__file__).resolve().parents[3]


def test_pi_runtime_catalog_matches_registry():
    names = [entry["name"] for entry in TOOLS]
    assert sorted(names) == sorted(TOOL_NAMES)
    assert all(entry["inputSchema"]["type"] == "object" for entry in TOOLS)


def test_standalone_teacher_tool_allowlist_matches_registry():
    source = (ROOT / "tools/dsh-teacher/patch.mjs").read_text(encoding="utf-8")
    blocks = re.findall(r"const teacherToolNames = (\[.*?\]);", source, re.DOTALL)
    assert len(blocks) == 1
    assert json.loads(blocks[0]) == sorted(TOOL_NAMES), "Run python backend/generate_teacher_tool_allowlists.py"
