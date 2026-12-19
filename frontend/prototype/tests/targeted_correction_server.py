"""Use real submission and review workflows with deterministic review findings."""

import os
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

server = runpy.run_path("tests/assessment_browser_server.py")
os.environ.update(AI_MODE="agent", AI_BASE_URL="https://test-agent.invalid", REVIEW_WORKFLOW="agent")
sys.path.insert(0, str(Path.cwd() / "tests/integration"))

from app.worker import drain, run_ai
from test_auto_review import report


def review(pack, config, root):
    snapshot = pack["snapshot"]
    title = snapshot["form"]["title"]
    if title.startswith("已归档"):
        return report(pack, config, root)
    proof = next(
        fid for fid, role in snapshot["file_roles"].items() if role == "contribution_proof"
    )
    result = report({"snapshot": {"file_ids": [proof]}}, config, root)
    if title.startswith("表单"):
        result["checks"][1].update(
            conclusion="non_compliant",
            explanation="请核对论文作者顺序",
            suggestion="请更正作者顺序",
        )
        return result
    result["checks"][-1].update(
        conclusion="non_compliant",
        explanation="本人贡献证明缺少导师签字",
        suggestion="请替换为已签字的本人贡献证明",
    )
    return result


def process(factory):
    run_ai(factory, processor=review)
    drain(factory)


with patch("app.worker.drain", process):
    server["main"]()
