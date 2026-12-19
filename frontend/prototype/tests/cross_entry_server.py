from importlib import import_module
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
        if request.user_message == "查看待审核专利":
            self.engine.query_for_agent(
                issue_token(),
                {
                    "review_status": "pending_review",
                    "year": 2026,
                    "patent_status": "published",
                    "application_number": "CN202610000002.0",
                },
                "draft",
                "list_patents",
            )
            return (
                '<a2ui>\nroot = DataTable("r1", ["title", "application_number", '
                '"application_date", "patent_status", "publication_date"])\n</a2ui>'
            )
        tool = {
            "查看待审核科研项目": "list_research_projects",
            "查看待审核软著": "list_software_copyrights",
        }[request.user_message]
        self.engine.query_for_agent(issue_token(), {"review_status": "pending_review"}, "draft", tool)
        return '<a2ui>\nroot = DataTable("r1", ["title"])\n</a2ui>'


def draft_app(*args, **kwargs):
    app = create_app(*args, **kwargs)
    engine = app.state.teacher_query_engine
    engine.planner = DraftPlanner(engine)
    return app


with patch("app.main.create_app", draft_app):
    server["main"]()
