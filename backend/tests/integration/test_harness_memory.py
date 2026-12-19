import pytest
from pydantic import ValidationError
from sqlalchemy import select

import test_workflow
import test_teacher_agent_tools
from app.db import AgentPreference, Supervision, User
from app.harness.memory import Preferences, load_preferences, read_preferences, save_preferences, search_history
from app.teacher_agent import ActorContext
from app.teacher_agent.contract import ForbiddenRoleError
from test_teacher_agent_conversations import CONVERSATIONS
from test_teacher_agent_tools import fact_answer, tool_result

clock = test_teacher_agent_tools.clock
agent = test_teacher_agent_tools.agent

env = test_workflow.env


@pytest.mark.parametrize("invalid", [
    {"verbosity": "free text"}, {"presentation": "html"}, {"user_id": "another"},
])
def test_preferences_reject_untyped_memory(invalid):
    with pytest.raises(ValidationError):
        Preferences.model_validate({"verbosity": None, "presentation": None, **invalid})


def test_preferences_are_private_replaceable_and_revocable(env):
    app, _, ids = env
    engine = app.state.teacher_query_engine
    teacher = ActorContext(ids["teacher"], "teacher")
    manager = ActorContext(ids["manager"], "manager")
    empty = Preferences(verbosity=None, presentation=None)
    brief = Preferences(verbosity="brief", presentation="table")
    assert save_preferences(engine, teacher, brief) == brief
    assert read_preferences(engine, teacher) == brief
    assert read_preferences(engine, manager) == empty
    with app.state.sessions.begin() as session:
        session.get(User, teacher.user_id).role = "manager"
    assert read_preferences(engine, teacher) == empty
    with app.state.sessions.begin() as session:
        session.get(User, teacher.user_id).role = "teacher"
    assert read_preferences(engine, teacher) == brief
    save_preferences(engine, teacher, Preferences(verbosity=None, presentation="chart"))
    with app.state.sessions() as session:
        assert load_preferences(session, teacher.user_id) == {"presentation": "chart"}
    assert save_preferences(engine, teacher, empty) == empty
    assert read_preferences(engine, teacher) == empty
    with app.state.sessions() as session:
        assert session.get(AgentPreference, (teacher.user_id, teacher.role)) is None
    save_preferences(engine, teacher, brief)
    with app.state.sessions.begin() as session:
        session.get(User, teacher.user_id).enabled = False
    with pytest.raises(ForbiddenRoleError):
        read_preferences(engine, teacher)
    with pytest.raises(ForbiddenRoleError):
        save_preferences(engine, teacher, empty)
    with pytest.raises(ForbiddenRoleError):
        search_history(engine, teacher, "查询")


def test_history_limits_matches_after_filtering(env):
    app, _, ids = env
    engine = app.state.teacher_query_engine
    teacher = ActorContext(ids["teacher"], "teacher")
    for index in range(51):
        engine.create_conversation(teacher, title=f"Paper {index}", idempotency_key=f"create-{index}")
    ordered = engine.list_conversations(teacher, limit=51)
    assert len(ordered) == 51
    assert search_history(engine, teacher, "paper") == ordered[:50]
    assert ordered[-1] in search_history(engine, teacher, ordered[-1].title)


def test_history_matches_only_visible_questions_and_active_titles(env, agent):
    app, clients, ids = env
    engine = app.state.teacher_query_engine
    teacher = ActorContext(ids["teacher"], "teacher")
    manager = ActorContext(ids["manager"], "manager")
    client = clients["teacher"]
    url = f"{CONVERSATIONS}/{agent.conversation}"

    def analyze(token):
        result = tool_result(agent.query(token, spec={"filters": [
            {"field": "student_name", "value": "演示学生一"},
        ]}))
        assert result["run"] == "r1"
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message="查询演示学生一的论文总数")
    assert response.status_code == 200, response.text
    expected = engine.list_conversations(teacher)
    assert [item.id for item in expected] == [agent.conversation]
    assert search_history(engine, teacher, " 成果查询 ") == expected
    assert search_history(engine, teacher, "论文总数") == expected
    assert search_history(engine, teacher, "paper_record_count") == []
    assert search_history(engine, manager, "成果查询") == []
    assert search_history(engine, manager, "论文总数") == []
    with app.state.sessions.begin() as session:
        session.scalar(select(Supervision).where(
            Supervision.teacher_id == teacher.user_id, Supervision.student_id == ids["student1"],
        )).valid_to = "2000-01-01"
    assert client.get(url).json()["turns"][0]["access_revoked"]
    assert search_history(engine, teacher, "论文总数") == []
    assert search_history(engine, teacher, "当时的查询范围已变更") == []
    engine.archive_conversation(teacher, agent.conversation)
    assert search_history(engine, teacher, "成果查询") == []
