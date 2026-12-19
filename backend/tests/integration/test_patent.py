from test_assessment_batch import finish_review
from test_attachment_analysis import AppEnv, read_analysis, upload_document
from test_dsh_achievement_queries import submit_record
from test_task_references import achievements, assessments, options
from test_teacher_agent_conversations import post_json

from app.seed_scenarios import docx_bytes
from app.submissions.attachment_analysis import run_analysis

APPLICATION: dict[str, object] = {
    "title": "一种水质检测装置",
    "patent_type": "发明",
    "application_number": "202410123456.7",
    "applicant": "某大学",
    "inventors": "合成成员、演示学生一",
    "inventor_order": 2,
    "application_date": "2024-02-29",
    "patent_status": "applied",
}


def test_patent_application_and_grant_preserve_distinct_evidence(
    app_env: AppEnv,
) -> None:
    app, clients, _ = app_env
    student = clients["student1"]
    proof = docx_bytes(
        "专利申请受理通知书",
        {"申请号": "202410123456.7", "发明人": "合成成员、演示学生一"},
    )
    url, file_id = upload_document(app_env, "受理.docx", proof, kind="patent")
    assert run_analysis(app.state.sessions, app.state.file_root)
    analysis = read_analysis(student, file_id)
    assert analysis.suggested_kind == "patent"
    (order,) = (item for item in analysis.candidates if item.field == "inventor_order")
    assert order.value == "2" and not order.auto_fill
    assert order.quote == "发明人：合成成员、演示学生一"
    draft = student.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": APPLICATION,
            "file_ids": [file_id],
            "file_roles": {file_id: "patent_application"},
        },
    )
    draft.raise_for_status()
    submitted = post_json(student, url + "/submit", {"expected_lock_version": 1})
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["ai_job_id"]
    finish_review(app_env, job_id)
    checks = (
        clients["teacher"].get(f"/api/v1/ai-jobs/{job_id}").json()["result"]["checks"]
    )
    assert any(
        item["rule_id"] == "FORM_COMPLETENESS" and item["conclusion"] == "compliant"
        for item in checks
    )
    achievements.archive(app_env, url.rsplit("/", 1)[1], submitted.json())
    archived = student.get(url).json()
    assert archived["status"] == "archived"
    update = post_json(
        student,
        url + "/updates",
        {
            "expected_lock_version": archived["lock_version"],
            "reason": "补充专利授权证书",
        },
    )
    update.raise_for_status()
    certificate = docx_bytes("专利证书", {"授权公告号": "CN123456789B"})
    upload = student.post(url + "/files", files={"file": ("授权.docx", certificate)})
    grant_id = upload.raise_for_status().json()["id"]
    granted = {
        **APPLICATION,
        "patent_status": "granted",
        "publication_number": "CN123456789A",
        "publication_date": "2024-06-07",
        "grant_number": "CN123456789B",
        "grant_date": "2025-06-07",
    }
    saved = student.patch(
        url + "/draft",
        json={
            "expected_lock_version": update.json()["lock_version"],
            "form": granted,
            "file_ids": [grant_id],
            "file_roles": {grant_id: "patent_certificate"},
        },
    )
    revised = post_json(
        student,
        url + "/submit",
        {"expected_lock_version": saved.raise_for_status().json()["lock_version"]},
    )
    assert revised.status_code == 202, revised.text
    snapshots = {
        item["snapshot"]["form"]["patent_status"]: item["snapshot"]
        for item in student.get(url).json()["versions"]
    }
    assert snapshots["applied"]["form"] == APPLICATION
    assert snapshots["applied"]["file_roles"] == {file_id: "patent_application"}
    assert snapshots["granted"]["form"] == granted
    assert snapshots["granted"]["file_roles"] == {grant_id: "patent_certificate"}


def test_scholarship_uses_one_archived_stage_per_application(app_env: AppEnv) -> None:
    student = app_env[1]["student1"]
    application, first = submit_record(
        app_env, "patent", APPLICATION, "patent_application"
    )
    achievements.archive(app_env, application, first)
    granted = {
        **APPLICATION,
        "patent_status": "granted",
        "grant_number": "CN123456789B",
        "grant_date": "2024-12-01",
    }
    grant, second = submit_record(app_env, "patent", granted, "patent_certificate")
    achievements.archive(app_env, grant, second)
    task = assessments.make_task(
        app_env,
        "scholarship",
        reference_kinds=[
            "paper",
            "patent",
            "competition",
            "exchange",
            "research_project",
            "software_copyright",
        ],
        reference_start="2024-01-01",
        reference_end="2024-12-31",
    )
    created = post_json(
        student, "/api/v1/submissions", {"kind": "scholarship", "task_id": task}
    )
    url = "/api/v1/submissions/" + created.raise_for_status().json()["id"]
    choices = options(student, url)
    assert choices["selected_ids"] == [grant]
    assert choices["eligible"][0].get("prefill") == {"patent_status": "granted"}
    attachment = student.post(
        url + "/files", files={"file": ("form.pdf", b"%PDF-1.7 test")}
    )
    student.patch(
        url + "/draft",
        json={
            "form": assessments.scholarship(
                patent_preliminary=8, patent_application_only=2
            ),
            "file_ids": [attachment.raise_for_status().json()["id"]],
            "reference_ids": [application, grant, grant],
            "expected_lock_version": 0,
        },
    ).raise_for_status()
    post_json(student, url + "/submit", {"expected_lock_version": 1}).raise_for_status()
    frozen = student.get(url).json()["versions"][0]["snapshot"]
    assert [r["version_id"] for r in frozen["references"]] == [second["version_id"]]
    assert frozen["form"]["patent_preliminary"] == 8
    assert frozen["scoring_form"]["patent_preliminary"] == 1
    assert frozen["scoring_form"]["patent_application_only"] == 0


def test_patent_rejects_missing_evidence_and_invalid_details(app_env: AppEnv) -> None:
    student = app_env[1]["student1"]
    url, file_id = upload_document(
        app_env, "证明.docx", docx_bytes("专利申请受理通知书", {}), kind="patent"
    )
    bad_role = student.patch(
        url + "/draft",
        json={
            "expected_lock_version": 0,
            "form": APPLICATION,
            "file_ids": [file_id],
            "file_roles": {file_id: "paper_fulltext"},
        },
    )
    assert bad_role.status_code == 422
    invalid: list[dict[str, object]] = [
        {},
        {"application_number": " "},
        {"application_date": "2025-02-29"},
        {"patent_status": "unknown"},
        {"inventors": "、"},
        {"inventor_order": True},
        {"inventor_order": 3},
        {"grant_date": "2023-06-07"},
    ]
    for version, fields in enumerate(invalid):
        saved = student.patch(
            url + "/draft",
            json={
                "expected_lock_version": version,
                "form": {**APPLICATION, **fields},
                "file_ids": [file_id] if fields else [],
            },
        )
        saved.raise_for_status()
        response = post_json(
            student, url + "/submit", {"expected_lock_version": version + 1}
        )
        assert response.status_code == 422, fields
    assert not student.get(url).json()["versions"]


def test_patent_stage_details_are_checked_only_on_submit(app_env: AppEnv) -> None:
    student = app_env[1]["student1"]
    url, file_id = upload_document(
        app_env, "公开.docx", docx_bytes("专利公开文件", {}), kind="patent"
    )
    published = {
        **APPLICATION,
        "patent_status": "published",
        "publication_number": "CN123456789A",
        "publication_date": "2024-06-07",
    }
    granted = {
        **published,
        "patent_status": "granted",
        "grant_number": "CN123456789B",
        "grant_date": "2024-06-08",
    }
    invalid = [
        ({**published, "publication_number": " "}, "公开号"),
        ({**published, "publication_date": ""}, "公开日期"),
        ({**published, "publication_date": "2024-02-28"}, "申请日期"),
        ({**granted, "grant_number": ""}, "授权公告号"),
        ({**granted, "grant_date": ""}, "授权日期"),
        ({**granted, "publication_number": ""}, "公开号"),
        ({**granted, "publication_date": ""}, "公开日期"),
        ({**granted, "grant_date": "2024-06-06"}, "不能早于公开日期"),
    ]
    for version, (form, message) in enumerate(invalid):
        student.patch(
            url + "/draft",
            json={
                "expected_lock_version": version,
                "form": form,
                "file_ids": [file_id],
            },
        ).raise_for_status()
        response = post_json(
            student, url + "/submit", {"expected_lock_version": version + 1}
        )
        assert response.status_code == 422 and message in response.text
        assert student.get(url).json()["draft"]["form"] == form
    student.patch(
        url + "/draft",
        json={
            "expected_lock_version": len(invalid),
            "form": published,
            "file_ids": [file_id],
        },
    ).raise_for_status()
    post_json(
        student, url + "/submit", {"expected_lock_version": len(invalid) + 1}
    ).raise_for_status()
    assert student.get(url).json()["versions"][0]["snapshot"]["form"] == published
