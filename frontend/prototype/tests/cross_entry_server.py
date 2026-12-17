from importlib import import_module
import json
from pathlib import Path
import runpy
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd()))
server = runpy.run_path("tests/assessment_browser_server.py")

create_app = import_module("app.main").create_app


class DraftPlanner:
    mode = "pi"

    def __init__(self, engine):
        self.engine = engine

    def analyze(self, request, issue_token):
        tool = {
            "查看待审核科研项目": "list_research_projects",
            "查看待审核软著": "list_software_copyrights",
        }[request.user_message]
        self.engine.query_for_agent(issue_token(), {"review_status": "pending_review"}, "draft", tool)
        return json.dumps({"surfaces": [{"component": "DataTable", "run": "r1", "fields": ["title"]}]})


def draft_app(*args, **kwargs):
    app = create_app(*args, **kwargs)
    engine = app.state.teacher_query_engine
    engine.planner = DraftPlanner(engine)
    return app


with patch("app.main.create_app", draft_app):
    server["main"]()
