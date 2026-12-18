from typing import cast

from sqlalchemy import select

import test_teacher_agent_tools
from app.db import AIJob, AgentRun, Supervision, User
from test_workflow import submitted
from app.harness.runs import RunJournal, recover
from app.teacher_agent.query_runs import query_scope
from test_teacher_agent_tools import text_answer

env = test_teacher_agent_tools.env
clock = test_teacher_agent_tools.clock
agent = test_teacher_agent_tools.agent

ROOT = "/api/v1/teacher-agent"


def test_teacher_preferences_and_runs_are_private_and_injected_on_the_next_turn(agent):
    teacher = agent.teacher
    other = agent.clients["manager"]
    url = ROOT + "/preferences"
    assert teacher.put(url, json={"text": "raw data"}).status_code == 422
    value = {"verbosity": "brief", "presentation": "table"}
    assert teacher.put(url, json=value).json() == value
    assert other.get(ROOT + "/harness").json()["preferences"]["verbosity"] is None
    assert agent.ask(lambda _: text_answer("你好"), message="讨论合成内容").status_code == 200
    assert agent.requests[-1].preferences == value
    state = teacher.get(ROOT + "/harness").json()
    assert state["can_steer"] and state["runtime"] == "pi"
    assert len(state["runs"]) == 1 and state["runs"][0]["status"] == "finished"
    assert other.get(ROOT + "/harness").json()["runs"] == []
    assert [c["id"] for c in teacher.get(ROOT + "/history?q=合成内容").json()] == [agent.conversation]
    assert other.get(ROOT + "/history?q=合成内容").json() == []
    assert teacher.put(url, json={}).status_code == 200
    assert agent.ask(lambda _: text_answer("你好"), key="second", version=1).status_code == 200
    assert not agent.requests[-1].preferences
    with agent.sessions.begin() as session:
        for row in session.scalars(select(Supervision).where(Supervision.teacher_id == agent.ids["teacher"])):
            session.delete(row)
    assert teacher.get(ROOT + "/harness").json()["runs"] == []
    path = f"{ROOT}/conversations/{agent.conversation}/turns/ask/runtime"
    assert teacher.get(path + "/events").status_code == 404


def test_review_summary_is_limited_to_current_supervision_and_contains_no_materials(env):
    app, clients, _ = env
    ident, _, _, _ = submitted(env)
    with app.state.sessions.begin() as session:
        job = session.scalar(select(AIJob).where(AIJob.submission_id == ident))
        job.config = {"mode": "dsh"}
        job.status = "running"
    url = ROOT + "/harness"
    assert clients["teacher"].get(url).json()["reviews"] == {"running": 1}
    assert clients["manager"].get(url).json()["reviews"] == {}
    with app.state.sessions.begin() as session:
        for row in session.scalars(select(Supervision)):
            session.delete(row)
    assert clients["teacher"].get(url).json()["reviews"] == {}


def test_recover_orphan_rechecks_permissions_and_retry_is_idempotent(agent: test_teacher_agent_tools.Agent):
    key = (agent.ids["teacher"], agent.conversation, "restart")
    with agent.sessions() as session:
        digest = query_scope(session, session.get_one(User, key[0]))[1]
    journal = RunJournal(agent.sessions, key, digest, "pi")
    journal.publish("running", "list_papers")
    runtime = f"{ROOT}/conversations/{agent.conversation}/turns/restart/runtime"
    assert agent.teacher.get(runtime).json()["activity"] == "核对论文明细"
    recover(agent.sessions)
    assert agent.teacher.get(ROOT + "/harness").json()["runs"][0]["status"] == "running"
    with agent.sessions.begin() as session:
        session.get_one(AgentRun, key).lease_until = "2000-01-01T00:00:00+00:00"
    recover(agent.sessions)
    recover(agent.sessions)
    history = agent.teacher.get(ROOT + "/harness").json()["runs"]
    assert history[0]["status"] == "interrupted" and history[0]["seq"] == 3
    assert "activity" not in agent.teacher.get(runtime).json()
    assert agent.teacher.get(runtime + "/events").text.count('"activity"') == 1
    assert not agent.requests
    assert agent.ask(lambda _: text_answer("完成"), key="restart").status_code == 200
    assert agent.ask(lambda _: text_answer("重复"), key="restart").status_code == 200
    assert len(agent.requests) == 1
    with agent.sessions() as session:
        run = session.get_one(AgentRun, key)
        assert run.status == "finished"
        assert set(cast(list[dict[str, object]], run.events)[-1]) == {"status", "at", "seq"}
    events = agent.teacher.get(
        f"{ROOT}/conversations/{agent.conversation}/turns/restart/runtime/events",
        headers={"Last-Event-ID": "3"},
    ).text
    assert "id: 4" in events and '"status": "finished"' in events
    assert "list_papers" not in events
