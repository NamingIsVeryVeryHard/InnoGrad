from fastapi.testclient import TestClient
from sqlalchemy import select

from app.access import relation
from app.db import Audit, Task
from app.worker import drain
from test_assessments import confirm_body, make_task, scholarship, submit
from test_dsh_teacher_mcp import call
from test_workflow import post


SUMMARY = "summarize_scholarships"
LIST = "list_scholarships"


def test_scholarship_counts_groups_and_lists(app_env):
    app, clients, ids = app_env
    first = make_task(app_env, "scholarship")
    second = make_task(app_env, "scholarship")
    url = f"/api/v1/students/{ids['student1']}/profile"
    clients["manager"].patch(url, json={
        "year": "2023级", "major": "智能教育", "direction": "学习分析", "stage": "开题",
    }).raise_for_status()
    sid, version, draft = submit(app_env, first, "scholarship", form=scholarship(title="卓越奖学金"))
    body = confirm_body(version)
    body["scores"]["papers"] = 9
    post(clients["teacher"], f"/api/v1/submissions/{sid}/assessment", body).raise_for_status()
    drain(app.state.sessions)
    other, _, _ = submit(app_env, second, "scholarship", form=scholarship(title="创新奖学金"))
    masters, _, _ = submit(app_env, first, "scholarship", name="student2", form=scholarship(title="卓越奖学金专项"))
    post(clients["student2"], "/api/v1/submissions", {"kind": "scholarship", "task_id": second}).raise_for_status()

    with TestClient(app) as teacher:
        teacher.headers["Authorization"] = "Bearer " + clients["teacher"].cookies["session"]
        batch = {"period": "2026-2027"}
        overview = call(teacher, SUMMARY, batch)
        for metric in overview["metrics"]:
            target = metric["drilldown"]
            assert target["tool"] == LIST and target["arguments"]["subject"] == metric["subject"]
            assert call(teacher, target["tool"], target["arguments"])["pagination"]["total"] == metric["value"]
        expected = {
            "task": {first: {sid, masters}, second: {other}},
            "title": {"卓越奖学金": {sid}, "卓越奖学金专项": {masters}, "创新奖学金": {other}},
            "degree": {"博士": {sid, other}, "硕士": {masters}},
            "major": {"智能教育": {sid, other}, "人工智能": {masters}},
            "review_status": {"archived": {sid}, "pending_review": {other, masters}},
            "grade": {"2023级": {sid, other}, "待补录": {masters}},
        }
        for dimension, groups in expected.items():
            summary = call(teacher, SUMMARY, {**batch, "group_by": dimension})
            counts = {metric["subject"]: metric["value"] for metric in summary["metrics"]}
            assert counts == {"application": 3, "student": 2}
            assert len(summary["breakdown"]) == len(groups)
            seen = set()
            for group in summary["breakdown"]:
                target = group["drilldown"]
                assert target["tool"] == LIST
                args = target["arguments"]
                assert args["period"] == batch["period"]
                value = args["task_id" if dimension == "task" else dimension]
                seen.add(value)
                items = call(teacher, target["tool"], args)["items"]
                assert {r["submission_id"] for r in items} == groups[value]
                assert group["record_count"] == len(items)
                assert group["student_count"] == len({r["student_id"] for r in items})
            assert seen == set(groups)

        for filters, matches in [
            ({"keyword": "卓越"}, {sid, masters}), ({"keyword": "评审任务"}, {sid, other, masters}),
            ({"task_id": second, "degree": "硕士"}, set[str]()), ({"period": "上个批次"}, set[str]()),
            ({"grade": "2023", "major": "智能教育", "review_status": "pending_review"}, {other}),
        ]:
            items = call(teacher, LIST, filters)["items"]
            assert {row["submission_id"] for row in items} == matches

        item, = call(teacher, LIST, {"title": "卓越奖学金"})["items"]
        assert {k: item[k] for k in ("student_id", "student_name", "student_number", "degree", "grade", "major")} == {
            "student_id": ids["student1"], "student_name": "演示学生一", "student_number": "student1",
            "degree": "博士", "grade": "2023级", "major": "智能教育",
        }
        assert (item["title"], item["task_id"], item["task_title"], item["period"], item["version_id"]) == (
            "卓越奖学金", first, "合成评审任务", batch["period"], version["version_id"],
        )
        assert item["total"] == 9
        pending, = call(teacher, LIST, {"task_id": second})["items"]
        assert pending["total"] is None
        file, = item["files"]
        assert file["download_url"] == f"http://testserver/api/v1/files/{draft['file_ids'][0]}/download"
        assert teacher.get(file["download_url"]).content == b"%PDF-1.7 test fixture"
        students = []
        for page in (1, 2):
            result = call(teacher, LIST, {"subject": "student", "page_size": 1, "page": page})
            assert result["pagination"] == {"page": page, "page_size": 1, "total": 2, "has_more": page == 1}
            students.extend(result["items"])
        assert {r["student_id"]: {a["submission_id"] for a in r["applications"]} for r in students} == {
            ids["student1"]: {sid, other}, ids["student2"]: {masters},
        }
        pages = [call(teacher, LIST, {"page_size": 2, "page": p}) for p in (1, 2)]
        assert [p["pagination"]["has_more"] for p in pages] == [True, False]
        assert [len(p["items"]) for p in pages] == [2, 1]
        assert {r["submission_id"] for p in pages for r in p["items"]} == {sid, other, masters}


def test_title_group_reports_tasks_from_matching_applications(app_env):
    app, clients, ids = app_env
    first = make_task(app_env, "scholarship", title="合成任务甲")
    second = make_task(app_env, "scholarship", title="合成任务乙")
    submit(app_env, first, "scholarship", form=scholarship(title="共享申请标题"))
    submit(app_env, first, "scholarship", name="student2", form=scholarship(title="共享申请标题"))
    submit(app_env, second, "scholarship", form=scholarship(title="共享申请标题"))
    with TestClient(app) as teacher:
        teacher.headers["Authorization"] = "Bearer " + clients["teacher"].cookies["session"]
        batch = {"period": "2026-2027"}
        call(teacher, SUMMARY, {**batch, "group_by": "task"})
        group, = call(teacher, SUMMARY, {**batch, "group_by": "title"})["breakdown"]
        assert group["label"] == "共享申请标题"
        assert (group["record_count"], group["student_count"]) == (3, 2)
        assert {row["task_id"]: (row["task_title"], row["record_count"]) for row in group["tasks"]} == {
            first: ("合成任务甲", 2), second: ("合成任务乙", 1),
        }

        with app.state.sessions.begin() as session:
            relation(session, ids["teacher"], ids["student1"]).valid_to = "2000-01-01"
        group, = call(teacher, SUMMARY, {**batch, "group_by": "title"})["breakdown"]
        assert group["tasks"] == [{"task_id": first, "task_title": "合成任务甲", "record_count": 1}]
        assert (group["record_count"], group["student_count"]) == (1, 1)


def test_resubmission_counts_once_and_only_lists_latest_evidence(app_env):
    app, clients, _ = app_env
    task = make_task(app_env, "scholarship")
    sid, first, draft = submit(app_env, task, "scholarship", form=scholarship(title="原申请"))
    url = f"/api/v1/submissions/{sid}"
    initial_score = confirm_body(first)
    initial_score["scores"]["papers"] = 9
    post(clients["teacher"], url + "/assessment", initial_score).raise_for_status()
    drain(app.state.sessions)
    student = clients["student1"]
    correction = post(student, url + "/corrections", {
        "reason": "更新申报材料", "expected_lock_version": student.get(url).json()["lock_version"],
    })
    correction.raise_for_status()
    request = correction.json()
    opened = post(clients["manager"], f"/api/v1/corrections/{request['id']}/handle", {
        "outcome": "approve", "opinion": "同意更正", "expected_lock_version": request["lock_version"],
    })
    opened.raise_for_status()
    file_ids = []
    for name in ("成绩单.pdf", "获奖证明.pdf"):
        upload = student.post(url + "/files", files={"file": (name, b"%PDF-1.7 revision", "application/pdf")})
        upload.raise_for_status()
        file_ids.append(upload.json()["id"])
    revised = student.patch(url + "/draft", json={
        **draft, "expected_lock_version": opened.json()["lock_version"],
        "form": scholarship(title="补正后的申请"), "file_ids": file_ids,
    })
    revised.raise_for_status()
    second = post(student, url + "/submit", {"expected_lock_version": revised.json()["lock_version"]})
    second.raise_for_status()
    with app.state.sessions.begin() as session:
        session.get(Task, task).period = "2026 秋季补报"
    with TestClient(app) as teacher:
        teacher.headers["Authorization"] = "Bearer " + clients["teacher"].cookies["session"]
        summary = call(teacher, SUMMARY, {})
        assert [m["value"] for m in summary["metrics"]] == [1, 1]
        assert call(teacher, LIST, {"keyword": "原申请"})["items"] == []
        assert call(teacher, LIST, {"period": "2026-2027"})["items"] == []
        row, = call(teacher, LIST, {"period": "2026 秋季补报"})["items"]
        assert row["period"] == "2026 秋季补报"
        assert (row["title"], row["version_id"], row["review_status"]) == (
            "补正后的申请", second.json()["version_id"], "pending_review",
        )
        assert {f["file_id"] for f in row["files"]} == set(file_ids)
        assert row["total"] is None
        post(clients["teacher"], url + "/assessment", confirm_body(second.json())).raise_for_status()
        scored, = call(teacher, LIST, {"review_status": "approved"})["items"]
        assert scored["total"] == 0


def test_scholarship_revocation_hides_applications_files_and_counts(app_env):
    app, clients, ids = app_env
    task_id = make_task(app_env, "scholarship", students=("student2",))
    submit(app_env, task_id, "scholarship", name="student2")
    with TestClient(app) as teacher:
        teacher.headers["Authorization"] = "Bearer " + clients["teacher"].cookies["session"]
        target, = call(teacher, SUMMARY, {"group_by": "task"})["breakdown"]
        drilldown = target["drilldown"]
        row, = call(teacher, drilldown["tool"], drilldown["arguments"])["items"]
        url = row["files"][0]["download_url"]
        assert teacher.get(url).status_code == 200
        other_task = make_task(app_env, "scholarship", students=("student1",))
        visible_id, _, _ = submit(app_env, other_task, "scholarship", name="student1")
        with app.state.sessions.begin() as session:
            relation(session, ids["teacher"], ids["student2"]).valid_to = "2000-01-01"
        assert teacher.get(url).status_code == 404
        remaining, = call(teacher, LIST, {})["items"]
        assert remaining["submission_id"] == visible_id
        assert [m["value"] for m in call(teacher, SUMMARY, {})["metrics"]] == [1, 1]
        for key in (task_id, "nonexistent"):
            query = {**drilldown["arguments"], "task_id": key}
            for subject in ("application", "student"):
                result = call(teacher, LIST, {**query, "subject": subject})
                assert result["items"] == [] and result["pagination"]["total"] == 0
            result = call(teacher, SUMMARY, {"task_id": key, "group_by": "task"})
            assert result["breakdown"] == [] and [m["value"] for m in result["metrics"]] == [0, 0]
        for tool, args in [(SUMMARY, {"group_by": "unknown"}), (LIST, {"page_size": 101}),
                           (LIST, {"page": "1"}), (SUMMARY, {"student_id": ids["student2"], "all_students": True})]:
            assert call(teacher, tool, args, is_error=True)["code"] == "INVALID_ARGUMENTS"
        denied = call(teacher, SUMMARY, {"student_id": ids["student2"]}, is_error=True)
        assert denied["code"] == "NOT_FOUND"
        assert denied == call(teacher, SUMMARY, {"student_id": "nonexistent"}, is_error=True)
    with app.state.sessions() as session:
        actions = set(session.scalars(select(Audit.action).where(Audit.actor_id == ids["teacher"])))
        assert {f"teacher_agent.{LIST}", f"teacher_agent.{SUMMARY}", "teacher_agent.query.error"} <= actions
