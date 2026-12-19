from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from app.db import QueryConversation, Supervision
from app.harness.runs import RunJournal
import test_workflow
from test_workflow import post

env = test_workflow.env


ROOT = "/api/v1/teacher-agent"
SESSIONS = ROOT + "/conversations"


def change(client, url, version, **fields):
    return client.patch(url, json={"expected_lock_version": version, **fields})


def test_manage_session_preserves_results_and_filters_history(env):
    _, clients, _ = env
    teacher = clients["teacher"]
    created = post(teacher, SESSIONS, {}).json()
    url = f"{SESSIONS}/{created['id']}"
    result = post(teacher, url + "/turns", {
        "expected_lock_version": 0, "input": {"mode": "structured_spec", "spec": {"domain": "paper"}},
    })
    assert result.status_code == 200, result.text
    original = teacher.get(url).json()
    assert original["latest_result"] is not None
    renamed = change(teacher, url, 1, title="  学期统计  ").json()
    assert renamed["title"] == "学期统计" and renamed["lock_version"] == 2
    assert change(teacher, url, 1, status="archived").status_code == 409
    archived = change(teacher, url, 2, status="archived").json()
    assert archived == {**renamed, "lock_version": 3, "status": "archived", "updated_at": archived["updated_at"]}
    assert teacher.delete(url).status_code == 204
    assert teacher.get(SESSIONS).json() == []
    assert teacher.get(ROOT + "/history", params={"q": "学期"}).json() == []
    assert teacher.get(SESSIONS + "?status=archived&limit=1").json() == [archived]
    assert teacher.get(SESSIONS + "?status=archived&offset=1").json() == []
    restored = change(teacher, url, 3, status="active").json()
    assert restored["lock_version"] == 4 and restored["status"] == "active"
    assert teacher.get(ROOT + "/history", params={"q": "学期"}).json() == [restored]
    detail = teacher.get(url).json()
    for field in ("latest_result", "turns", "active_query"):
        assert detail[field] == original[field]


def test_session_ownership_validation_and_privacy(env):
    _, clients, ids = env
    teacher, manager = clients["teacher"], clients["manager"]
    created = post(teacher, SESSIONS, {}).json()
    url = f"{SESSIONS}/{created['id']}"
    for fields in ({}, {"title": "  "}, {"title": "a" * 81}, {"status": "deleted"}, {"title": None},
                   {"title": "统计", "status": "archived"}, {"teacher_id": ids["teacher"], "title": "统计"}):
        assert change(teacher, url, 0, **fields).status_code == 422
    assert teacher.patch(url, json={"title": "统计"}).status_code == 422
    assert change(teacher, url, False, title="统计").status_code == 422
    assert teacher.get(SESSIONS + "?status=deleted").status_code == 422
    for title in ("演示学生一的成果", ids["student1"]):
        response = change(teacher, url, 0, title=title)
        assert response.status_code == 422 and title not in response.text
    assert teacher.get(SESSIONS).json() == [created]
    assert change(manager, url, 0, title="统计").status_code == 404
    assert manager.delete(url).status_code == 404
    assert teacher.delete(url).status_code == 204
    assert manager.get(SESSIONS + "?status=archived").json() == []
    assert change(manager, url, 1, status="active").status_code == 404


def test_only_one_change_can_use_the_same_version(env):
    _, clients, _ = env
    teacher = clients["teacher"]
    cid = post(teacher, SESSIONS, {}).json()["id"]
    url = f"{SESSIONS}/{cid}"
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda title: change(teacher, url, 0, title=title), ["春季统计", "秋季统计"]))
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner = next(response.json() for response in responses if response.status_code == 200)
    assert winner["lock_version"] == 1
    assert teacher.get(SESSIONS).json() == [winner]


def test_restore_rechecks_scope_without_overwriting_saved_history(env):
    app, clients, ids = env
    teacher = clients["teacher"]
    cid = post(teacher, SESSIONS, {}).json()["id"]
    url = f"{SESSIONS}/{cid}"
    result = post(teacher, url + "/turns", {"input": {"mode": "structured_spec", "spec": {"domain": "paper"}}})
    assert result.status_code == 200, result.text
    assert teacher.delete(url).status_code == 204
    with app.state.sessions.begin() as session:
        link = session.scalar(select(Supervision).where(Supervision.teacher_id == ids["teacher"],
                                                        Supervision.student_id == ids["student1"]))
        link.valid_to = "2000-01-01"
    assert change(teacher, url, 2, status="active").status_code == 409
    assert teacher.get(url).json()["latest_result"] is None
    assert teacher.get(SESSIONS + "?status=archived").json()[0]["lock_version"] == 2


def test_separate_worker_blocks_management_until_finished(env):
    app, clients, ids = env
    teacher = clients["teacher"]
    cid = post(teacher, SESSIONS, {}).json()["id"]
    url = f"{SESSIONS}/{cid}"
    with app.state.sessions() as session:
        digest = session.get(QueryConversation, cid).scope_digest_snapshot
    journal = RunJournal(app.state.sessions, (ids["teacher"], cid, "other-worker"), digest, "pi")
    for status in ("waiting", "running", "stopping"):
        if status != "waiting":
            journal.publish(status)
        assert change(teacher, url, 0, title="统计").status_code == 409
        assert change(teacher, url, 0, status="archived").status_code == 409
        assert teacher.delete(url).status_code == 409
    journal.publish("cancelled")
    assert change(teacher, url, 0, title="统计").status_code == 200
