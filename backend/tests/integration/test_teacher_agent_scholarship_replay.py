from app.db import QueryRun, User
from app.teacher_agent.contract import QuerySpecAdapter, ScholarshipQuerySpec, StudentIdFilter
from app.teacher_agent.queries import materialize
from app.teacher_agent.query_runs import query_scope, record_run
from app.teacher_agent.scholarships import ScholarshipListInput, ScholarshipSummaryInput, scholarship_spec
from test_assessments import make_task, scholarship, submit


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
