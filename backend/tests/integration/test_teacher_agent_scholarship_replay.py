import pytest

from app.db import QueryRun, User, Version
from app.teacher_agent.contract import (
    MetricCard, QueryPatch, QuerySpecAdapter, ResultEnvelope, ScholarshipQuerySpec, StudentIdFilter, apply_patch,
)
from app.teacher_agent.queries import materialize
from app.teacher_agent.query_runs import query_scope, record_run
from app.teacher_agent.scholarships import ScholarshipListInput, ScholarshipSummaryInput, scholarship_spec
from test_assessments import make_task, scholarship, submit
from test_teacher_agent_conversations import AppEnv


def test_scholarship_runs_replay_current_applications(app_env):
    app, _, ids = app_env
    task = make_task(app_env, "scholarship")
    sid, version, _ = submit(app_env, task, "scholarship", form=scholarship(title="卓越奖学金"))
    submit(app_env, task, "scholarship", name="student2", form=scholarship(title="卓越奖学金"))
    second = make_task(app_env, "scholarship")
    submit(app_env, second, "scholarship", name="student2", form=scholarship(title="卓越奖学金专项"))
    with app.state.sessions() as session:
        teacher = session.get(User, ids["teacher"])
        scope = query_scope(session, teacher)
        assert record_run(session, teacher, ScholarshipQuerySpec(), scope).status == "unsupported_domain"
        spec = scholarship_spec(ScholarshipSummaryInput(keyword="卓越", group_by="task"))
        assert spec.source == "applications"
        result = record_run(session, teacher, spec, scope)
        session.flush()
        saved = session.get(QueryRun, result.query_run_id)
        assert saved.metric_receipt == {"application_count": 3, "applicant_count": 2}
        replay = QuerySpecAdapter.validate_python(saved.applied_query)
        assert replay == spec
        filtered = replay.model_copy(update={"filters": [StudentIdFilter(value=ids["student1"])]})
        result = materialize(session, teacher, filtered, run_id="replay", data_as_of="now", scope_recomputed=True)
        assert result.summary.scope_recomputed
        assert [(g.group_key, g.record_count) for g in result.summary.breakdown] == [({"task_id": task}, 1)]
        assert [source.version_id for source in result.sources] == [version["version_id"]]
        assert result.items[0].application_id == sid

        def run(**kwargs):
            spec = scholarship_spec(ScholarshipListInput(**kwargs))
            return record_run(session, teacher, QuerySpecAdapter.validate_json(spec.model_dump_json()), scope)

        for selector in ({"student_name": result.items[0].student_name},
                         {"student_number": result.items[0].student_number}):
            assert [item.application_id for item in run(**selector).items] == [sid]
        page = run(subject="student", page=2, page_size=1, period="2026-2027")
        assert page.pagination.total == 2 and page.pagination.page == 2
        assert len(page.items) == 1 and page.items[0].item_kind == "student_summary"
        assert {metric.key: metric.value for metric in page.summary.metrics} == saved.metric_receipt
        students = run(subject="student", period="2026-2027")
        assert sorted(item.matched_record_count for item in students.items) == [1, 2]
        assert len(students.sources) == 3
        assert run(task_id=None).pagination.total == 0
        assert run(title="卓越奖学金", task_id=task, degree="博士", review_status="pending_review").pagination.total == 1
        outside = replay.model_copy(update={"filters": [StudentIdFilter(operator="in", value=[ids["teacher"]])]})
        assert record_run(session, teacher, outside, scope).pagination.total == 0


def test_remove_scholarship_filter_retains_other_filters_and_restarts_pagination(app_env: AppEnv) -> None:
    _, clients, _ = app_env
    teacher = clients["teacher"]
    task = make_task(app_env, "scholarship")
    for name in ("student1", "student2"):
        submit(app_env, task, "scholarship", name=name)
    root = "/api/v1/teacher-agent"
    query = {
        "domain": "scholarship", "source": "applications", "operation": "list",
        "application_filters": {"task_id": task, "review_status": "pending_review"},
        "page": 2, "page_size": 1,
    }
    run = teacher.post(root + "/query", json=query).raise_for_status().json()
    path = f"{root}/runs/{run['query_run_id']}/drilldown?region=inline"
    response = teacher.post(path, json={"remove_filter": "review_status"})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["applied_query"]["application_filters"] == {"task_id": task}
    assert result["pagination"]["page"] == 1
    assert teacher.post(path, json={"remove_filter": "degree"}).is_client_error


def test_scholarship_sort_and_include_apply_before_pagination(app_env):
    app, clients, ids = app_env
    clients["manager"].patch(f"/api/v1/students/{ids['student1']}/profile", json={
        "year": "2023级", "major": "智能教育", "direction": "学习分析", "stage": "开题",
    }).raise_for_status()
    task = make_task(app_env, "scholarship")
    first, version, _ = submit(app_env, task, "scholarship")
    second, later, _ = submit(app_env, task, "scholarship", name="student2")
    with app.state.sessions() as session:
        session.get(Version, version["version_id"]).created_at = "2026-01-01T00:00:00+08:00"
        session.get(Version, later["version_id"]).created_at = "2026-01-02T00:00:00+08:00"
        session.flush()
        teacher = session.get(User, ids["teacher"])

        def query(**options):
            spec = ScholarshipQuerySpec(source="applications", operation="list", page_size=1, **options)
            return record_run(session, teacher, spec, query_scope(session, teacher))

        for field in ("submitted_at", "student_name", "year"):
            ascending = query(sort={"field": field, "direction": "asc"}, include=["items"])
            assert [item.application_id for item in ascending.items] == [first]
            assert ascending.summary.metrics == []
            assert [source.version_id for source in ascending.sources] == [version["version_id"]]
            assert query(sort={"field": field, "direction": "desc"}).items[0].application_id == second
        metrics = query(include=["metrics"])
        assert metrics.pagination.total == 2 and metrics.items == metrics.sources == []
        assert {card.key: card.value for card in metrics.summary.metrics} == {"application_count": 2, "applicant_count": 2}
        evidence = query(include=["sources"])
        assert evidence.items == evidence.summary.metrics == []
        assert [source.version_id for source in evidence.sources] == [later["version_id"]]
        assert query(include=["students"]).items[0].student_id == ids["student2"]


def test_scholarship_drilldowns_preserve_group_details_and_selection(app_env):
    app, _, ids = app_env
    first = make_task(app_env, "scholarship", title="任务甲")
    second = make_task(app_env, "scholarship", title="任务乙")
    one, _, _ = submit(app_env, first, "scholarship")
    submit(app_env, first, "scholarship", name="student2")
    two, _, _ = submit(app_env, second, "scholarship")
    with app.state.sessions() as session:
        teacher = session.get(User, ids["teacher"])
        scope = query_scope(session, teacher)
        spec = ScholarshipQuerySpec(source="applications", application_group="title", include=["metrics"],
                                    application_filters={"period": "2026-2027", "keyword": "合成"},
                                    filters=[StudentIdFilter(value=ids["student1"])])
        result = ResultEnvelope.model_validate_json(record_run(session, teacher, spec, scope).model_dump_json())
        group, = result.summary.breakdown
        assert group.group_key == {"title": "合成奖学金申报"}
        assert {(task.task_id, task.task_title, task.record_count) for task in group.tasks} == {
            (first, "任务甲", 1), (second, "任务乙", 1),
        }
        for row in [*result.summary.metrics, group]:
            patch = row.drilldown_patch
            target = apply_patch(spec, patch)
            assert target.operation == "list" and target.application_group is None
            assert target.filters == spec.filters
            expected = {"period": "2026-2027", "keyword": "合成"}
            if row is group:
                expected.update(group.group_key)
            assert target.model_dump()["application_filters"] == expected
            page = record_run(session, teacher, target, scope)
            if isinstance(row, MetricCard) and row.key == "applicant_count":
                assert target.distinct_subject == "applicant"
                student, = page.items
                assert {record.application_id for record in student.applications} == {one, two}
                assert {record.title for record in student.applications} == {"合成奖学金申报"}
                assert {record.source_ids[0] for record in student.applications} == set(student.source_ids)
            else:
                assert target.distinct_subject == "application"
                assert {item.application_id for item in page.items} == {one, two}


def test_scholarship_null_group_drills_into_only_missing_titles(app_env):
    app, _, ids = app_env
    task = make_task(app_env, "scholarship")
    assert isinstance(task, str)
    missing, version, _ = submit(app_env, task, "scholarship")
    submit(app_env, task, "scholarship", name="student2")
    with app.state.sessions() as session:
        old = session.get(Version, version["version_id"])
        old.snapshot = {**old.snapshot, "form": {}}
        session.flush()
        teacher = session.get(User, ids["teacher"])
        scope = query_scope(session, teacher)
        spec = scholarship_spec(ScholarshipSummaryInput(group_by="title", task_id=task))
        result = record_run(session, teacher, spec, scope)
        group, = [row for row in result.summary.breakdown if row.label == "未填写"]
        assert group.group_key == {"title": None}
        patch = QueryPatch.model_validate_json(group.drilldown_patch.model_dump_json(exclude_none=True))
        assert patch.application_filters == {"title": None, "task_id": task}
        page = record_run(session, teacher, apply_patch(spec, patch), scope)
        assert [item.application_id for item in page.items] == [missing]


def test_scholarship_only_reports_null_filters_that_match_missing_values():
    nullable = {"grade": None, "major": None, "degree": None, "title": None, "task_id": None}
    raw = {**nullable, "review_status": None, "keyword": None, "period": None}
    queries = [
        ScholarshipQuerySpec(source="applications", application_filters=raw),
        scholarship_spec(ScholarshipSummaryInput(**raw)),
    ]
    for query in queries:
        assert query.model_dump()["application_filters"] == nullable
        assert query.application_filters.model_dump(exclude_unset=True) == nullable


def test_scholarship_patch_replaces_filters_and_rejects_unsupported_options():
    spec = ScholarshipQuerySpec(source="applications", page=2, application_filters={"task_id": "old"})
    cleared = apply_patch(spec, QueryPatch(application_filters={}))
    assert cleared.model_dump()["application_filters"] == {} and cleared.page == 1
    missing = apply_patch(cleared.model_copy(update={"page": 2}), QueryPatch(application_filters={"title": None}))
    assert missing.page == 1 and missing.model_dump()["application_filters"] == {"title": None}
    with pytest.raises(ValueError):
        apply_patch(ScholarshipQuerySpec(), QueryPatch(application_filters={"title": "title"}))
    for include in (["portrait"], ["metrics", "metrics"]):
        with pytest.raises(ValueError):
            ScholarshipQuerySpec(source="applications", include=include)
    assert ScholarshipQuerySpec(include=["portrait"]).source == "reserved"
