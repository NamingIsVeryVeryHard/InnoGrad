import json
from pathlib import Path

from app.harness.contracts import tool_names
from app.teacher_agent.mcp_tools import PUBLIC_TOOLS, TOOLS, TOOL_NAMES

ROOT = Path(__file__).resolve().parents[3]


def test_pi_runtime_catalog_matches_registry():
    names = [entry["name"] for entry in TOOLS]
    assert sorted(names) == sorted(TOOL_NAMES)
    assert all(entry["inputSchema"]["type"] == "object" for entry in TOOLS)


def test_standalone_teacher_tool_allowlist_matches_registry():
    source = (ROOT / "tools/dsh-teacher/teacher-tools.json").read_text(encoding="utf-8")
    names = sorted(tool_names(PUBLIC_TOOLS))
    assert json.loads(source) == names, "Run python backend/generate_teacher_tool_allowlists.py"
