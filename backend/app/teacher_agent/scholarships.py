"""教师 MCP 奖学金申请统计与名单查询。"""

from collections import Counter, defaultdict
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, select

from ..db import AssessmentReview, Decision, Submission, Task, Version, now
from .contract import METRIC_CATALOG, Pagination, StudentDegree, VisibleReviewStatus, year_aliases
from .queries import _evidence_files, _roster


class _ScholarshipFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    period: str | None = Field(None, min_length=1, max_length=80, description="申报批次，精确匹配。")
    task_id: str | None = Field(None, min_length=1, max_length=36, description="任务 ID，显式传 null 查询未关联任务的申请。")
    title: str | None = Field(None, min_length=1, max_length=200, description="学生提交的申请标题，精确匹配。显式传 null 查询缺失标题的申请。")
    keyword: str | None = Field(None, min_length=1, max_length=200, description="申请标题或任务标题包含的关键词。")
    review_status: VisibleReviewStatus | None = Field(None, description="按申请当前审核状态筛选，省略时查询所有已提交申请。")
    degree: StudentDegree | None = Field(None, description="学生学位，显式传 null 查询空白学位。")
    grade: str | None = Field(None, min_length=1, max_length=30, description="学生入学年级，如 2023级，显式传 null 查询空白年级。")
    major: str | None = Field(None, min_length=1, max_length=100, description="学生专业，显式传 null 查询空白专业。")


class ScholarshipSummaryInput(_ScholarshipFilters):
    group_by: Literal["review_status", "task", "title", "degree", "grade", "major"] | None = Field(
        None, description="可选的分组维度。title 按学生提交的申请标题分组，task 按任务分组。每组返回下钻参数。")


class ScholarshipListInput(_ScholarshipFilters):
    subject: Literal["application", "student"] = Field(
        "application", description="application 列出申请，student 列出去重学生及其命中的全部申请。")
    page: int = Field(1, ge=1, le=500)
    page_size: int = Field(50, ge=1, le=100)


_SCHOLARSHIP_PROFILE_FIELDS = ("degree", "grade", "major")
_REVIEW_LABELS = {"pending_review": "待审核", "returned": "已退回", "approved": "已通过", "archived": "已归档"}


def _profile_value(field, value):
    if field == "grade":
        value = year_aliases(value)[0]
    return value.strip() or None


def _application_title(value):
    return (value.strip() or None) if isinstance(value, str) else None


def _matching_applications(session, student_ids, params):
    roster = {
        student_id: {"student_id": student_id, "student_name": row["student_name"],
                     "student_number": row["student_number"], "degree": row["degree"],
                     "grade": row["year"], "major": row["major"]}
        for student_id, row in _roster(session, student_ids, []).items()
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
            Version.number.label("version_number"), Version.snapshot["form"]["title"].as_string().label("title"),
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
    return {"tool": "list_scholarships", "arguments": {**filters, "subject": subject}}


def _summary(params, roster, applications):
    filters = params.model_dump(exclude={"group_by"}, exclude_unset=True)
    student_count = len({row.student_id for row in applications})
    metrics = []
    for key, value, subject in (("application_count", len(applications), "application"),
                                ("applicant_count", student_count, "student")):
        definition = METRIC_CATALOG[key]
        metrics.append({"key": key, "value": value, "subject": subject, "label": definition.label,
                        "unit": definition.unit, "drilldown": _drilldown(filters, subject)})

    breakdown = []
    dimension = params.group_by
    if dimension is not None:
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
        for value, rows in sorted(groups.items(), key=lambda group: (group[0] is None, group[0] or "")):
            group_key = {filter_field: value}
            label = value or "未填写"
            if dimension == "task":
                label = rows[0].task_title or (value if value is not None else "未关联任务")
            elif dimension == "review_status":
                label = _REVIEW_LABELS[value]
            group = {"group_key": group_key, "label": label, "record_count": len(rows),
                     "student_count": len({row.student_id for row in rows}),
                     "drilldown": _drilldown({**filters, **group_key}, "application")}
            if dimension == "title":
                tasks = Counter((row.task_id, row.task_title) for row in rows)
                group["tasks"] = [
                    {"task_id": task_id, "task_title": task_title, "record_count": count}
                    for (task_id, task_title), count in tasks.items()
                ]
            breakdown.append(group)
    return {"summary": f"共有 {len(applications)} 份符合条件的奖学金申请，涉及 {student_count} 名学生。",
            "metrics": metrics, "breakdown": breakdown}


def _listing(session, params, roster, applications, base_url):
    by_student = params.subject == "student"
    groups = defaultdict(list)
    for row in applications:
        groups[row.student_id if by_student else row.submission_id].append(row)
    start = (params.page - 1) * params.page_size
    end = start + params.page_size
    page = list(groups.values())[start:end]
    file_ids = {row.submission_id: tuple(dict.fromkeys(row.file_ids)) for rows in page for row in rows
                if isinstance(row.file_ids, list)}
    files = _evidence_files(session, file_ids)

    items = []
    for rows in page:
        student = roster[rows[0].student_id]
        records = [
            {field: value for field, value in row.items() if field != "file_ids"} | {"files": [
                file.model_dump() | {"download_url": base_url + file.download_url}
                for file_id in file_ids.get(row.submission_id, ())
                if (file := files.get((row.submission_id, file_id))) is not None
            ]}
            for row in rows
        ]
        if by_student:
            items.append({**student, "matched_record_count": len(records), "applications": records})
        else:
            items.append({**student, **records[0]})
    total = len(groups)
    label = "名学生" if by_student else "份奖学金申请"
    pagination = Pagination(page=params.page, page_size=params.page_size, total=total, has_more=end < total)
    return {"summary": f"共有 {total} {label}符合查询条件。", "items": items, "pagination": pagination.model_dump()}


def query_scholarships(session, student_ids, params, base_url):
    data_as_of = now()
    roster, applications = _matching_applications(session, student_ids, params)
    if isinstance(params, ScholarshipSummaryInput):
        data = _summary(params, roster, applications)
    else:
        data = _listing(session, params, roster, applications, base_url)
    return {"status": "ok", "basis": "submitted_latest", "data_as_of": data_as_of, **data}
