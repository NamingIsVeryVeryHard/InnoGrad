"""教师 MCP 奖学金申请统计与名单查询。"""

from collections import Counter, defaultdict
from typing import Literal, cast, get_args

from pydantic import Field
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ..db import AssessmentReview, Decision, Submission, Task, Version
from .contract import (
    METRIC_CATALOG, REVIEW_LABELS, BreakdownRow, EvidenceFile, EvidenceLinks, EvidenceSource, MetricCard, Pagination, QueryPatch, ResultEnvelope,
    ResultSummary, ScholarshipFilters, ScholarshipGroup, ScholarshipQuerySpec, ScholarshipRecordItem,
    ScholarshipTaskCount, StudentSelection, StudentSummaryItem, VisibleReviewStatus, year_aliases,
)
from .queries import evidence_files, _roster


class ScholarshipSummaryInput(StudentSelection, ScholarshipFilters):
    group_by: ScholarshipGroup | None = Field(
        None, description="可选的分组维度。title 按学生提交的申请标题分组，task 按任务分组。每组返回下钻参数。")

    def to_spec(self) -> ScholarshipQuerySpec:
        return scholarship_spec(self)

    def format_payload(self, result: ResultEnvelope, base_url: str) -> dict[str, object]:
        return scholarship_payload(result, self, base_url)


class ScholarshipListInput(StudentSelection, ScholarshipFilters):
    subject: Literal["application", "student"] = Field(
        "application", description="application 列出申请，student 列出去重学生及其命中的全部申请。")
    page: int = Field(1, ge=1, le=500)
    page_size: int = Field(50, ge=1, le=100)

    def to_spec(self) -> ScholarshipQuerySpec:
        return scholarship_spec(self)

    def format_payload(self, result: ResultEnvelope, base_url: str) -> dict[str, object]:
        return scholarship_payload(result, self, base_url)


SCHOLARSHIP_TOOLS: dict[str, tuple[type[ScholarshipSummaryInput | ScholarshipListInput], str, str]] = {
    "summarize_scholarships": (
        ScholarshipSummaryInput,
        "统计奖学金",
        (
            "统计当前导师范围内已提交的奖学金申请份数和去重学生数。"
            "按一个维度分组时，每组提供可直接执行的 list_scholarships 下钻参数。"
            "按申请标题分组时，breakdown[].tasks 列出该标题所属的各项任务和对应份数。"
        ),
    ),
    "list_scholarships": (
        ScholarshipListInput,
        "查询奖学金",
        (
            "分页列出奖学金申请或去重学生，并提供最新提交版本、核定总分及原件链接。"
            "追问时传入完整筛选条件，查看指定分组时使用该组的 drilldown.arguments。"
        ),
    ),
}


_SCHOLARSHIP_PROFILE_FIELDS = ("degree", "grade", "major")


def _profile_value(field, value):
    if field == "grade":
        value = year_aliases(value)[0]
    return value.strip() or None


def _application_title(value):
    return (value.strip() or None) if isinstance(value, str) else None


def _matching_applications(session, scope, spec):
    params = spec.application_filters
    roster = {
        student_id: {"student_id": student_id, "student_name": row["student_name"],
                     "student_number": row["student_number"], "degree": row["degree"],
                     "grade": row["year"], "major": row["major"],
                     "direction": row["direction"], "stage": row["stage"]}
        for student_id, row in _roster(session, scope, spec.filters).items()
    }
    profile_filters = params.model_dump(include=set(_SCHOLARSHIP_PROFILE_FIELDS), exclude_unset=True)
    profile_filters = {field: _profile_value(field, value) if value is not None else None
                       for field, value in profile_filters.items()}
    if profile_filters:
        roster = {student_id: student for student_id, student in roster.items()
                  if all(_profile_value(field, student[field]) == value for field, value in profile_filters.items())}
    if not roster:
        return roster, []

    query = (
        select(
            Submission.id.label("submission_id"), Submission.student_id, Submission.task_id,
            Submission.status.label("review_status"), Version.id.label("version_id"),
            Version.number.label("version_number"), Version.created_at.label("submitted_at"),
            Version.snapshot["form"]["title"].as_string().label("title"),
            Version.snapshot["file_ids"].label("file_ids"), Task.title.label("task_title"), Task.period,
            AssessmentReview.result["total"].label("total"),
        )
        .select_from(Submission)
        .join(Version, and_(Version.id == Submission.current_version_id, Version.submission_id == Submission.id))
        .outerjoin(Task, Task.id == Submission.task_id)
        .outerjoin(Decision, and_(Decision.version_id == Version.id, Decision.outcome == "approved",
                                  Submission.status.in_(("approved", "archived"))))
        .outerjoin(AssessmentReview, and_(AssessmentReview.version_id == Decision.version_id,
                                          AssessmentReview.conclusion == "scored"))
        .where(Submission.kind == "scholarship", Submission.student_id.in_(roster),
               Submission.status.in_(get_args(VisibleReviewStatus)))
        .order_by(Version.created_at.desc(), Submission.id)
    )
    if "task_id" in params.model_fields_set:
        query = query.where(Submission.task_id == params.task_id)
    if params.period is not None:
        query = query.where(Task.period == params.period)
    if params.review_status is not None:
        query = query.where(Submission.status == params.review_status)

    keyword = params.keyword.casefold() if params.keyword else None
    applications = []
    for row in session.execute(query).mappings():
        title = _application_title(row.title)
        if "title" in params.model_fields_set and title != params.title:
            continue
        if keyword is not None and not any(keyword in (value or "").casefold() for value in (title, row.task_title)):
            continue
        applications.append(row)
    return roster, applications


def _drilldown(filters, subject):
    return QueryPatch(operation="list", page=1, distinct_subject=subject, application_filters=filters,
                      include=["metrics", "items", "sources"])


def _breakdown(dimension, filters, roster, applications):
    if dimension is None:
        return []
    filter_field = "task_id" if dimension == "task" else dimension
    groups = defaultdict(list)
    for row in applications:
        if dimension in _SCHOLARSHIP_PROFILE_FIELDS:
            value = _profile_value(dimension, roster[row.student_id][dimension])
        elif dimension == "title":
            value = _application_title(row.title)
        else:
            value = row[filter_field]
        groups[value].append(row)

    breakdown = []
    for value, rows in sorted(groups.items(), key=lambda group: (group[0] is None, group[0] or "")):
        group_key = {filter_field: value}
        label = value or "未填写"
        tasks = []
        if dimension == "task":
            label = rows[0].task_title or (value if value is not None else "未关联任务")
        elif dimension == "review_status":
            label = REVIEW_LABELS[value]
        elif dimension == "title":
            counts = Counter((row.task_id, row.task_title) for row in rows)
            tasks = [ScholarshipTaskCount(task_id=task_id, task_title=title, record_count=count)
                     for (task_id, title), count in counts.items()]
        breakdown.append(BreakdownRow(
            group_key=group_key, label=label, record_count=len(rows), student_count=len({row.student_id for row in rows}),
            tasks=tasks, drilldown_patch=_drilldown({**filters, **group_key}, "application"),
        ))
    return breakdown


def _page(session: Session, spec, roster, applications):
    by_student = spec.distinct_subject == "applicant" or "students" in spec.include
    groups = defaultdict(list)
    for row in applications:
        groups[row.student_id if by_student else row.submission_id].append(row)
    start = (spec.page - 1) * spec.page_size
    end = start + spec.page_size
    pagination = Pagination(page=spec.page, page_size=spec.page_size, total=len(groups), has_more=end < len(groups))
    include_items = bool({"items", "students"}.intersection(spec.include))
    if not include_items and "sources" not in spec.include:
        return [], [], pagination

    def sort_value(rows):
        latest = rows[0]
        if spec.sort.field == "submitted_at":
            return latest.submitted_at
        field = "grade" if spec.sort.field == "year" else "student_name"
        return roster[latest.student_id][field]

    page = sorted(groups.values(), key=sort_value, reverse=spec.sort.direction == "desc")[start:end]
    file_ids: dict[str, tuple[str, ...]] = {row.submission_id: tuple(dict.fromkeys(row.file_ids)) for rows in page for row in rows
                if isinstance(row.file_ids, list)}
    files = evidence_files(session, file_ids)
    items, sources = [], []
    for rows in page:
        student_id = rows[0].student_id
        student = roster[student_id]
        portrait = f"/api/v1/students/{student_id}/portrait"
        common = {key: student[key] for key in ("student_id", "student_name", "student_number", "degree", "major")}
        records = []
        for row in rows:
            submission_id = cast(str, row.submission_id)
            submission_url = f"/api/v1/submissions/{submission_id}"
            attachments: list[EvidenceFile] = []
            for file_id in file_ids.get(submission_id, ()):
                attachment = files.get((submission_id, file_id))
                if attachment:
                    attachments.append(attachment)
            sources.append(EvidenceSource(
                source_id=row.version_id, kind="scholarship", student_id=student_id, submission_id=row.submission_id,
                version_id=row.version_id, version_number=row.version_number, portrait_url=portrait,
                submission_url=submission_url, files=attachments,
            ))
            if include_items:
                records.append(ScholarshipRecordItem(
                    **common, year=student["grade"], application_id=row.submission_id, campaign_year=row.period or "",
                    title=_application_title(row.title), task_id=row.task_id, task_title=row.task_title, total=row.total,
                    application_status=row.review_status, submitted_at=row.submitted_at, source_ids=[row.version_id],
                    links=EvidenceLinks(portrait_url=portrait, submission_url=submission_url),
                ))
        if by_student and include_items:
            items.append(StudentSummaryItem(
                **common, year=student["grade"], direction=student["direction"], stage=student["stage"],
                matched_record_count=len(rows), status_counts=Counter(row.review_status for row in rows),
                source_ids=[row.version_id for row in rows], links=EvidenceLinks(portrait_url=portrait),
                applications=records,
            ))
        else:
            items.extend(records)
    return items, sources, pagination


def scholarship_spec(params: ScholarshipListInput | ScholarshipSummaryInput) -> ScholarshipQuerySpec:
    filters = ScholarshipFilters(**params.model_dump(include=set(ScholarshipFilters.model_fields), exclude_unset=True))
    selection = [{"field": field, "value": value} for field, value in params.selection().items()]
    if isinstance(params, ScholarshipSummaryInput):
        return ScholarshipQuerySpec(source="applications", filters=selection, application_filters=filters,
                                    application_group=params.group_by)
    return ScholarshipQuerySpec(
        source="applications", filters=selection, application_filters=filters, operation="list",
        distinct_subject="applicant" if params.subject == "student" else "application",
        page=params.page, page_size=params.page_size,
    )


def scholarship_result(session: Session, spec: ScholarshipQuerySpec, scope: list[str], run_id: str,
                       stamp: str, recomputed: bool) -> ResultEnvelope:
    roster, applications = _matching_applications(session, scope, spec)
    filters = spec.application_filters.model_dump(exclude_unset=True)
    student_count = len({row.student_id for row in applications})
    metrics = []
    if "metrics" in spec.include:
        for key, value in (("application_count", len(applications)), ("applicant_count", student_count)):
            definition = METRIC_CATALOG[key]
            metrics.append(MetricCard(
                key=key, value=value, subject=definition.subject, label=definition.label, unit=definition.unit,
                drilldown_patch=_drilldown(filters, definition.subject),
            ))
    summary = ResultSummary(
        headline=f"共有 {len(applications)} 份符合条件的奖学金申请，涉及 {student_count} 名学生。",
        metrics=metrics, breakdown=_breakdown(spec.application_group, filters, roster, applications),
        data_as_of=stamp, basis=spec.basis, scope_student_count=len(scope), scope_recomputed=recomputed,
        notice="按奖学金申请的最新提交版本统计，申请学生按身份去重。",
    )
    items, sources, pagination = _page(session, spec, roster, applications)
    return ResultEnvelope(query_run_id=run_id, applied_query=spec, summary=summary, items=items,
                          pagination=pagination, sources=sources)


def scholarship_payload(result: ResultEnvelope, params: ScholarshipSummaryInput | ScholarshipListInput, base_url: str) -> dict[str, object]:
    spec = result.applied_query
    summary = result.summary
    data: dict[str, object] = {"status": result.status, "basis": summary.basis, "data_as_of": summary.data_as_of}
    if spec.operation == "aggregate":
        selection = {"all_students": True} if params.all_students else params.selection()

        def summary_row(row):
            payload = row.model_dump(exclude={"drilldown_patch"})
            patch = row.drilldown_patch
            subject = "student" if patch.distinct_subject == "applicant" else "application"
            if isinstance(row, MetricCard):
                payload.pop("group_key")
                payload["subject"] = subject
            payload["drilldown"] = {
                "tool": "list_scholarships",
                "arguments": {**selection, **patch.application_filters, "subject": subject},
            }
            return payload

        return data | {"summary": summary.headline, "metrics": [summary_row(card) for card in summary.metrics],
                       "breakdown": [summary_row(row) for row in summary.breakdown]}

    sources = {source.source_id: source for source in result.sources}

    def application(record: ScholarshipRecordItem) -> dict[str, object]:
        source = sources[record.source_ids[0]]
        return {
            "submission_id": record.application_id, "student_id": record.student_id, "task_id": record.task_id,
            "review_status": record.application_status, "version_id": source.version_id,
            "version_number": source.version_number, "title": record.title, "task_title": record.task_title,
            "period": record.campaign_year or None, "total": record.total,
            "files": [file.model_dump() | {"download_url": base_url + file.download_url} for file in source.files],
        }

    items: list[object] = []
    for item in result.items:
        student = item.model_dump(include={"student_id", "student_name", "student_number", "degree", "major"})
        student["grade"] = item.year
        if isinstance(item, StudentSummaryItem):
            items.append(student | {"matched_record_count": item.matched_record_count,
                                    "applications": [application(record) for record in item.applications]})
        else:
            assert isinstance(item, ScholarshipRecordItem)
            items.append(student | application(item))
    label = "名学生" if spec.distinct_subject == "applicant" or "students" in spec.include else "份奖学金申请"
    return data | {"summary": f"共有 {result.pagination.total} {label}符合查询条件。",
                   "items": items, "pagination": result.pagination.model_dump()}
