import pytest
from sqlalchemy import bindparam, text

from app.db import Archive, Decision, QueryRun, StudentProfile, Submission, Supervision, User, Version, now, uid
from app.teacher_agent.contract import PAPER_STATUS_DATE_FIELD
from test_teacher_agent_conversations import ROOT
import test_teacher_agent_tools as tools
from test_teacher_agent_tools import assert_persisted, fact_answer, tool_result

agent, clock, env = tools.agent, tools.clock, tools.env


PUBLISHED = {"field": "publication_status", "operator": "eq", "value": "published"}


@pytest.fixture
def mixed_papers(env, established_supervision):
    app, _, ids = env
    teacher = ids["teacher"]
    with app.state.sessions.begin() as session:
        for name, degree, supervised in [
            ("accepted_only", "博士", True), ("submitted_only", "硕士", True), ("outside", "博士", False),
        ]:
            student = User(id=uid(), username=name, name=name, role="student", password_hash="unused")
            session.add(student)
            ids[name] = student.id
            session.flush()
            session.add(StudentProfile(user_id=student.id, number=name, degree=degree,
                                       year="2025级", major="合成专业", direction="合成方向"))
            if supervised:
                session.add(Supervision(teacher_id=teacher, student_id=student.id, valid_from=established_supervision))

        for owner, status, title in [
            ("student1", "published", "合成甲"), ("student1", "published", "合成乙"),
            ("student2", "published", "合成丙"), ("accepted_only", "accepted", "发表过的研究"),
            ("submitted_only", "submitted", "合成投稿"), ("outside", "published", "组外论文"),
        ]:
            paper = Submission(id=uid(), student_id=ids[owner], reviewer_id=teacher,
                               kind="paper", status="archived")
            session.add(paper)
            session.flush()
            version = Version(id=uid(), submission_id=paper.id, number=1, snapshot={"form": {
                "title": title, "publication_status": status, PAPER_STATUS_DATE_FIELD[status]: "2026-05-01",
            }})
            session.add(version)
            session.flush()
            decision = Decision(id=uid(), version_id=version.id, reviewer_id=teacher, outcome="approved", opinion="")
            session.add(decision)
            session.flush()
            archive = Archive(id=uid(), version_id=version.id, decision_id=decision.id)
            session.add(archive)
            paper.current_version_id, paper.effective_archive_id = version.id, archive.id
    return env


def test_student_name_overlapping_another_students_title(mixed_papers, agent):
    with agent.sessions.begin() as session:
        session.get(User, agent.ids["student2"]).name = "合成乙"

    login = agent.teacher.cookies["session"]
    public = tool_result(agent.query(login, name="summarize_papers", keyword="合成乙"))
    drill = next(row["drilldown"] for row in public["metrics"] if row["key"] == "paper_record_count")
    assert drill["arguments"]["keyword"] == "合成乙"
    external = tool_result(agent.query(login, name=drill["tool"], **drill["arguments"]))
    assert [item["student_id"] for item in external["items"]] == [agent.ids["student1"]]

    def analyze(token):
        for name in ("list_papers", "summarize_papers"):
            error = tool_result(agent.query(token, name=name, keyword="合成乙"), is_error=True)
            assert error["code"] == "RETRYABLE_TOOL_INPUT"
        summary = tool_result(agent.query(token, name="summarize_papers", title_contains="合成乙", year=2026))
        scope = summary["applied_query"]
        assert scope["time_range"] == {"from": "2026-01-01", "to": "2026-12-31", "field": "status_date"}
        assert scope["filters"] == [{"field": "title", "operator": "contains"}]
        assert "合成乙" not in str(scope)
        drill = summary["drilldowns"]["paper_record_count"]
        assert drill["arguments"]["title_contains"] == "合成乙"
        titles = tool_result(agent.query(token, name=drill["tool"], **drill["arguments"]))
        assert [item["student_id"] for item in titles["items"]] == [agent.ids["student1"]]
        student = tool_result(agent.query(token, name="list_papers", student_name="合成乙"))
        assert [item["title"] for item in student["items"]] == ["合成丙"]
        assert student["applied_query"]["filters"] == [
            {"field": "student_id", "operator": "eq", "value": "selected-student"},
        ]
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message="查合成乙同学的论文")
    assert response.status_code == 200, response.text


def check_query(agent, view, card, *, filters, records, students, breakdown):
    assert view["metrics"]["paper_record_count"] == records
    assert view["metrics"]["paper_student_count"] == students
    assert view["breakdown"] == breakdown
    assert card["query_run_id"] == view["query_run_id"]
    assert card["applied_query"]["filters"] == filters
    with agent.sessions() as session:
        assert session.get(QueryRun, view["query_run_id"]).applied_query == card["applied_query"]
    replay = agent.teacher.get(f"{ROOT}/runs/{view['query_run_id']}")
    assert replay.status_code == 200, replay.text
    assert replay.json()["applied_query"] == card["applied_query"]


def group(field, value, records, students):
    return {"group_key": {field: value}, "record_count": records, "student_count": students}


@pytest.mark.parametrize(("message", "statuses", "group_by"), [
    ("统计已发表和已录用的论文", ["published", "accepted"], []),
    ("按发表状态统计论文", [], ["publication_status"]),
    ("只看已发表的论文", ["published"], []),
    ("按发表状态分组统计论文", [], ["publication_status"]),
    ("按发表状态分组统计所有论文", [], ["publication_status"]),
    ("按发表状态分组统计已发表论文", ["published"], ["publication_status"]),
], ids=["combined-statuses", "implicit-group", "published-only", "explicit-group", "all-grouped", "published-grouped"])
def test_mcp_publication_status(mixed_papers, agent, message, statuses, group_by):
    app, _, ids = mixed_papers
    as_of = now()
    expected_filters = []
    if statuses:
        expected_filters = [PUBLISHED] if len(statuses) == 1 else [
            {"field": "publication_status", "operator": "in", "value": statuses},
        ]

    def analyze(token):
        tool_result(agent.query(token, spec={"filters": expected_filters, "group_by": group_by}))
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message=message)
    assert response.status_code == 200, response.text
    card, = response.json()["results"]

    statement = text("""
        WITH scoped_papers AS (
            SELECT paper.student_id,
                   json_extract(version.snapshot, '$.form.publication_status') AS publication_status
            FROM submissions AS paper
            JOIN supervisions AS supervision ON supervision.student_id = paper.student_id
            JOIN archives AS archive ON archive.id = paper.effective_archive_id
            JOIN submission_versions AS version ON version.id = archive.version_id
                AND version.submission_id = paper.id
            JOIN review_decisions AS decision ON decision.id = archive.decision_id
                AND decision.version_id = version.id AND decision.outcome = 'approved'
            WHERE paper.kind = 'paper' AND paper.status = 'archived'
                AND supervision.teacher_id = :teacher_id AND supervision.valid_from <= :as_of
                AND (supervision.valid_to IS NULL OR supervision.valid_to > :as_of)
        ), matching_papers AS (
            SELECT student_id, publication_status FROM scoped_papers
            WHERE :all_statuses OR publication_status IN :statuses
        )
        SELECT publication_status, count(*) AS record_count, count(DISTINCT student_id) AS student_count
        FROM matching_papers
        GROUP BY publication_status
        UNION ALL
        SELECT NULL, count(*), count(DISTINCT student_id)
        FROM matching_papers
    """).bindparams(bindparam("statuses", expanding=True))
    with app.state.sessions() as session:
        rows = session.execute(statement, {
            "teacher_id": ids["teacher"], "as_of": as_of,
            "all_statuses": not statuses, "statuses": statuses,
        })
        counts = {status: (records, students) for status, records, students in rows}

    records, students = counts.pop(None)
    expected_metrics = {"paper_record_count": records, "paper_student_count": students}
    for status in ("published", "accepted", "submitted"):
        records, students = counts.get(status, (0, 0))
        expected_metrics[f"paper_{status}_record_count"] = records
        expected_metrics[f"paper_{status}_student_count"] = students
    expected_breakdown = [group("publication_status", status, *counts[status])
                          for status in sorted(counts)] if group_by else []

    query = card["applied_query"]
    summary = card["summary"]
    actual = {
        "basis": query["basis"], "filters": query["filters"], "group_by": query["group_by"],
        "metrics": {item["key"]: item["value"] for item in summary["metrics"]},
        "breakdown": [{key: item[key] for key in ("group_key", "record_count", "student_count")}
                      for item in summary["breakdown"]],
    }
    assert actual == {
        "basis": "current_effective_archives", "filters": expected_filters, "group_by": group_by,
        "metrics": expected_metrics, "breakdown": expected_breakdown,
    }


@pytest.mark.parametrize(("message", "spec", "metric", "unit", "breakdown"), [
    ("学生发表了多少篇论文？", {}, "paper_record_count", "篇", []),
    ("有多少名学生发表过论文？", {"distinct_subject": "student"}, "paper_student_count", "人", []),
    ("按学位分组，博士生和硕士生各发表了多少篇论文？", {"group_by": ["degree"]},
     "paper_record_count", "篇", [group("degree", "博士", 2, 1), group("degree", "硕士", 1, 1)]),
    ("已发表的论文有多少篇？", {}, "paper_record_count", "篇", []),
])
def test_agent_supplies_published_filter(mixed_papers, agent, message, spec, metric, unit, breakdown):
    views = []

    def analyze(token):
        view = tool_result(agent.query(token, spec={**spec, "filters": [PUBLISHED]}))
        views.append(view)
        return fact_answer(metric)

    response = agent.ask(analyze, message=message)
    assert response.status_code == 200, response.text
    body = response.json()
    view, = views
    card, = body["results"]
    check_query(agent, view, card, filters=[PUBLISHED], records=3, students=2, breakdown=breakdown)
    assert body["turn"]["resolved_query"] == card["applied_query"]
    assert card["applied_query"]["distinct_subject"] == spec.get("distinct_subject", "paper_record")
    if metric == "paper_student_count":
        assert {item["student_id"]: item["matched_record_count"] for item in card["items"]} == {
            agent.ids["student1"]: 2, agent.ids["student2"]: 1,
        }
    else:
        assert {item["title"] for item in card["items"]} == {"合成甲", "合成乙", "合成丙"}
    block, = body["turn"]["answer"]["blocks"]
    assert (block["type"], block["run"], block["metric"]) == ("Fact", "r1", metric)
    assert view["metrics"][metric] == (2 if unit == "人" else 3)
    assert_persisted(agent, turns=1, runs=1)


@pytest.mark.parametrize(("message", "spec", "records", "students", "breakdown"), [
    ("学生发表了多少篇论文？", {}, 5, 4, []),
    ("各种发表状态共有多少篇论文？", {}, 5, 4, []),
    ("各种发表状态共涉及多少名学生？", {"distinct_subject": "student"}, 5, 4, []),
    ("按发表状态分组统计论文", {"group_by": ["publication_status"]}, 5, 4,
     [group("publication_status", "accepted", 1, 1),
      group("publication_status", "published", 3, 2),
      group("publication_status", "submitted", 1, 1)]),
    ("按学位分组统计所有发表状态的论文篇数", {"group_by": ["degree"]}, 5, 4,
     [group("degree", "博士", 3, 2), group("degree", "硕士", 2, 2)]),
    ("标题包含‘发表过’的论文有多少篇？",
     {"filters": [{"field": "title", "operator": "contains", "value": "发表过"}]}, 1, 1, []),
    ("标题包含发表过的研究的论文有多少篇？",
     {"filters": [{"field": "title", "operator": "contains", "value": "发表过的研究"}]}, 1, 1, []),
    ("有多少篇论文已经录用但还没发表？",
     {"filters": [{"field": "publication_status", "operator": "eq", "value": "accepted"}]}, 1, 1, []),
    ("有哪些尚未发表过的论文？",
     {"filters": [{"field": "publication_status", "operator": "neq", "value": "published"}]}, 2, 2, []),
])
def test_publication_controls_keep_the_tool_scope(mixed_papers, agent, message, spec, records, students, breakdown):
    views = []

    def analyze(token):
        views.append(tool_result(agent.query(token, spec=spec)))
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message=message)
    assert response.status_code == 200, response.text
    card, = response.json()["results"]
    view, = views
    check_query(agent, view, card, filters=spec.get("filters", []), records=records,
                students=students, breakdown=breakdown)


def test_mcp_teacher_dialogue_groups_all_publication_statuses(mixed_papers, agent):
    overview = {"group_by": ["publication_status"], "time_range": {
        "field": "status_date", "from": "2026-01-01", "to": "2026-12-31",
    }}

    def group_all(token):
        tool_result(agent.query(token, spec=overview))
        return fact_answer("paper_record_count")

    def doctoral_students(token):
        tool_result(agent.query(token, spec={**overview, "filters": [{"field": "degree", "value": "博士"}]}))
        return fact_answer("paper_record_count")

    def published_only(token):
        tool_result(agent.query(token, spec={"filters": [PUBLISHED]}))
        return fact_answer("paper_record_count")

    grouped = agent.ask(group_all, message="按发表状态分组统计2026年论文")
    doctoral = agent.ask(doctoral_students, key="doctoral", message="只看博士", version=1)
    published = agent.ask(published_only, key="published", message="只看已发表的论文", version=2)

    assert grouped.status_code == doctoral.status_code == published.status_code == 200
    grouped_body = grouped.json()
    grouped_card = grouped_body["results"][0]
    assert grouped_card["applied_query"]["filters"] == []
    assert grouped_card["applied_query"]["group_by"] == ["publication_status"]
    grouped_metrics = {item["key"]: item["value"] for item in grouped_card["summary"]["metrics"]}
    assert grouped_metrics["paper_record_count"] == 5
    assert grouped_metrics["paper_student_count"] == 4
    assert [
        {key: item[key] for key in ("group_key", "record_count", "student_count")}
        for item in grouped_card["summary"]["breakdown"]
    ] == [
        group("publication_status", "accepted", 1, 1),
        group("publication_status", "published", 3, 2),
        group("publication_status", "submitted", 1, 1),
    ]

    doctoral_card, = doctoral.json()["results"]
    assert doctoral_card["applied_query"]["time_range"] == overview["time_range"]
    assert doctoral_card["applied_query"]["group_by"] == ["publication_status"]
    assert doctoral_card["applied_query"]["filters"] == [{"field": "degree", "operator": "eq", "value": "博士"}]
    assert {row["group_key"]["publication_status"]: row["record_count"]
            for row in doctoral_card["summary"]["breakdown"]} == {"accepted": 1, "published": 2}

    published_card = published.json()["results"][0]
    assert published_card["applied_query"]["group_by"] == []
    assert published_card["applied_query"]["time_range"] is None
    assert published_card["applied_query"]["filters"] == [PUBLISHED]
    published_metrics = {item["key"]: item["value"] for item in published_card["summary"]["metrics"]}
    assert published_metrics["paper_record_count"] == 3
    assert published_metrics["paper_student_count"] == 2


def test_mixed_intent_keeps_independent_cards(mixed_papers, agent):
    views = []

    def analyze(token):
        views.append(tool_result(agent.query(token, spec={"group_by": ["publication_status"]})))
        views.append(tool_result(agent.query(token, spec={"operation": "list", "filters": [PUBLISHED]})))
        return fact_answer("paper_record_count", "paper_record_count")

    response = agent.ask(analyze, message="先汇总所有发表状态，再看已发表的论文。")
    assert response.status_code == 200, response.text
    overview, listing = response.json()["results"]
    check_query(agent, views[0], overview, filters=[], records=5, students=4, breakdown=[
        group("publication_status", "accepted", 1, 1), group("publication_status", "published", 3, 2),
        group("publication_status", "submitted", 1, 1),
    ])
    check_query(agent, views[1], listing, filters=[PUBLISHED], records=3, students=2, breakdown=[])
    assert {item["title"] for item in views[1]["items"]} == {"合成甲", "合成乙", "合成丙"}
    assert_persisted(agent, turns=1, runs=2)


@pytest.mark.parametrize("separator", ["？", "。", "；", "\n"])
def test_separate_questions_keep_the_all_papers_card(mixed_papers, agent, separator):
    views = []

    def analyze(token):
        views.append(tool_result(agent.query(token, spec={"operation": "list", "filters": [PUBLISHED]})))
        views.append(tool_result(agent.query(token, spec={})))
        return fact_answer("paper_record_count", "paper_record_count")

    response = agent.ask(analyze, message=f"学生发表了哪些论文{separator}所有论文总共有多少篇？")
    assert response.status_code == 200, response.text
    listing, total = response.json()["results"]
    check_query(agent, views[0], listing, filters=[PUBLISHED], records=3, students=2, breakdown=[])
    check_query(agent, views[1], total, filters=[], records=5, students=4, breakdown=[])


def test_negative_roster_question_does_not_force_positive_status(mixed_papers, agent):

    def analyze(token):
        tool_result(agent.query(token, spec={"distinct_subject": "student"}))
        return fact_answer("paper_record_count")

    response = agent.ask(analyze, message="哪些学生没有发表过论文？")
    assert response.status_code == 200, response.text
    card, = response.json()["results"]
    assert card["applied_query"]["filters"] == []
