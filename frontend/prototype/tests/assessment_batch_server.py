"""Run rules reviews alongside attachment analysis in the reference fixture."""

import runpy
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd()))
from app.submissions.attachment_analysis import run_analysis
from app.worker import run_ai


def process(factory, root):
    run_analysis(factory, root)
    run_ai(factory, root)


with patch("app.submissions.attachment_analysis.run_analysis", process):
    runpy.run_path(str(Path(__file__).with_name("task_references_server.py")))
