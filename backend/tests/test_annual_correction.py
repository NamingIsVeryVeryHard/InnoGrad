from app.worker import drain, run_ai
from test_annual_worker_delivery import accepted, processor
from test_workflow import post


pytest_plugins = ["test_annual_worker_delivery"]


def test_approved_annual_correction_preserves_opinion_and_recognition(annual):
    app, clients, url, file_id, form, first = annual
    student, other_student = clients["student1"], clients["student2"]
    factory, root = app.state.sessions, app.state.test_file_root
    assert run_ai(factory, root, processor)
    drain(factory)
    original = accepted(student.get(url))
    archive = original["effective_archive"]
    assert archive["number"] == 1
    assert archive["version_id"] == first["version_id"]

    reason = "补充阶段节点"
    requested = accepted(
        post(
            student,
            url + "/corrections",
            {"expected_lock_version": original["lock_version"], "reason": reason},
        )
    )
    opinion = "请补上 2027 年 3 月数据核查节点。"
    payload = {
        "expected_lock_version": requested["lock_version"],
        "outcome": "approve",
        "opinion": opinion,
    }
    handle = "/api/v1/corrections/" + requested["id"] + "/handle"
    assert post(clients["teacher"], handle, payload).status_code == 403
    assert accepted(post(clients["manager"], handle, payload))["status"] == "opened"

    opened = accepted(student.get(url))
    assert opened["status"] == opened["annual_review"]["state"] == "returned"
    assert opened["annual_review"]["can_edit"]
    assert opened["effective_archive"] == archive
    assert opened["corrections"] == [
        {
            "id": requested["id"],
            "reason": reason,
            "status": "opened",
            "opinion": opinion,
            "archive_id": archive["id"],
        }
    ]
    assert other_student.get(url).status_code == 404
    assert other_student.get(f"/api/v1/files/{file_id}/download").status_code == 404

    saved = accepted(
        student.patch(
            url + "/draft",
            json={
                **opened["draft"],
                "form": {**form, "plan": "2027 年 3 月核查原始数据。"},
                "expected_lock_version": opened["lock_version"],
            },
        )
    )
    assert accepted(student.get(url))["effective_archive"] == archive
    second = accepted(
        post(student, url + "/submit", {"expected_lock_version": saved["lock_version"]})
    )
    assert accepted(student.get(url))["effective_archive"] == archive
    assert run_ai(factory, root, processor)
    drain(factory)
    final = accepted(student.get(url))
    assert final["status"] == "archived"
    assert final["effective_archive"]["version_id"] == second["version_id"]
    assert final["effective_archive"]["number"] == 2
    assert final["corrections"][0]["status"] == "completed"
    assert final["corrections"][0]["opinion"] == opinion
