"""Shared achievement search for teacher chat and MCP."""

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..submissions.forms import submission_display_title
from ..db import now
from ..access import scope_ids
from .contract import (
    METRIC_CATALOG, AchievementQuerySpec, AchievementRecordItem, AchievementTimeRange, MetricCard, EvidenceLinks, EvidenceSource, ResultEnvelope, ResultSummary,
    ISO_DATE_PATTERN, DegreeFilter, MajorFilter, Pagination, ReviewStatusFilter, StudentDegree,
    VisibleReviewStatus, YearFilter,
)
from .queries import _evidence_files, _form_date, _matches, _query_roster, _roster, _versions


class _AchievementListInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    year: int | None = Field(None, ge=1, le=9999, description="按成果日期筛选自然年，如 2026。")
    date_from: Annotated[str, Field(pattern=ISO_DATE_PATTERN)] | None = Field(
        None, description="起始日期（含），与 date_to 同传，与 year 互斥。")
    date_to: Annotated[str, Field(pattern=ISO_DATE_PATTERN)] | None = Field(
        None, description="结束日期（含），格式 YYYY-MM-DD。")
    review_status: VisibleReviewStatus | None = Field(
        None, description="默认查询当前有效归档。指定未归档的审核状态时查询最新提交版本。")
    degree: StudentDegree | None = None
    grade: str | None = Field(None, min_length=1, max_length=30, description="学生入学年级，如 2023级。")
    major: str | None = Field(None, min_length=1, max_length=100)
    keyword: str | None = Field(None, min_length=1, max_length=300, description="成果名称包含的关键词，不区分大小写。")
    page: int = Field(1, ge=1, le=500)
    page_size: int = Field(50, ge=1, le=100)

    @model_validator(mode="after")
    def validate_dates(self):
        if (self.date_from is None) != (self.date_to is None):
            raise ValueError("请同时提供 date_from 和 date_to。")
        if self.date_from is None:
            return self
        if self.year is not None:
            raise ValueError("year 与日期范围只能选择一种。")
        if date.fromisoformat(self.date_from) > date.fromisoformat(self.date_to):
            raise ValueError("起始日期不能晚于结束日期。")
        return self

    def date_bounds(self):
        if self.year is not None:
            return f"{self.year:04}-01-01", f"{self.year:04}-12-31"
        if self.date_from is not None:
            return self.date_from, self.date_to
        return None


class _CopyrightListInput(_AchievementListInput):
    registration_status: Literal["unregistered", "applying", "registered"] | None = None
    registration_number: str | None = Field(None, min_length=1, max_length=64, description="登记号，精确匹配。")


class _ProjectListInput(_AchievementListInput):
    student_role: Literal["lead", "core_member", "participant", "other"] | None = None


class _CompetitionListInput(_AchievementListInput):
    award_level: str | None = Field(
        None, min_length=1, max_length=200,
        description="精确匹配完整奖项，含层级和等次，例如 国家级一等奖、校级二等奖。教师指定完整奖项时必须传入。",
    )
    organizer: str | None = Field(None, min_length=1, max_length=300, description="主办方，精确匹配。")


class _ExchangeListInput(_AchievementListInput):
    participation_mode: Literal["attend", "talk", "poster", "practice_task"] | None = None


@dataclass(frozen=True)
class _Category:
    model: type[_AchievementListInput]
    kind: str
    label: str
    date_field: str
    date_label: str
    fields: tuple[str, ...]
    count_fields: tuple[str, ...] = ()
    names_fields: tuple[str, ...] = ()
    query_guidance: str = ""

    @property
    def description(self):
        return f"分页列出当前导师范围内的{self.label}申报。默认查询有效归档，按{self.date_label}筛选日期。{self.query_guidance}"

    def project(self, form):
        fields = {key: form[key] for key in (*self.fields, "title") if isinstance(form.get(key), str)}
        fields["title"] = submission_display_title(self.kind, fields)
        fields[self.date_field] = _form_date(form.get(self.date_field))
        for key in self.count_fields:
            if type(form.get(key)) is int:
                fields[key] = form[key]
        for key in self.names_fields:
            value = form.get(key)
            if isinstance(value, list) and all(isinstance(name, str) for name in value):
                fields[key] = value
        return fields


ACHIEVEMENT_TOOLS = {
    "list_software_copyrights": _Category(
        _CopyrightListInput, "software_copyright", "软件著作权", "registration_date", "登记日期",
        ("software_name", "version", "development_work", "registration_status", "registration_number"),
        names_fields=("copyright_holders",),
    ),
    "list_research_projects": _Category(
        _ProjectListInput, "research_project", "科研项目阶段成果", "completion_date", "阶段完成日期",
        ("project_name", "student_role", "role_description", "stage_deliverables"),
    ),
    "list_competitions": _Category(
        _CompetitionListInput, "competition", "竞赛与获奖", "award_date", "获奖日期",
        ("competition_name", "organizer", "award_level", "my_role", "proof_mode", "publicity_url"),
        count_fields=("team_size",),
        query_guidance="教师指定奖项时，在首次查询就传入完整 award_level，并同时传入年份等其余条件。"
                       "例如「2026 年国家级一等奖」传 year=2026、award_level=国家级一等奖。"
                       "按指定奖项查询为空时直接报告零条，不扩大到全年或其他奖项。",
    ),
    "list_academic_exchanges": _Category(
        _ExchangeListInput, "exchange", "学术交流", "activity_date", "活动开始日期",
        ("activity_name", "end_date", "participation_mode", "location_or_organizer", "presentation_title",
         "practice_task_description", "participation_summary", "reference_url"),
    ),
}


def achievement_spec(category, params):
    bounds = params.date_bounds()
    values = params.model_dump(exclude={"year", "date_from", "date_to", "page", "page_size"}, exclude_none=True)
    fields = {"grade": "year", "keyword": "title"}
    return AchievementQuerySpec(
        domain=category.kind, page=params.page, page_size=params.page_size,
        basis="current_effective_archives" if params.review_status in (None, "archived") else "submitted_latest",
        time_range=AchievementTimeRange(field=category.date_field, date_from=bounds[0], date_to=bounds[1]) if bounds else None,
        filters=[{"field": fields.get(key, key), "value": value} for key, value in values.items()],
    )


def list_achievements(session, user, category, params, base_url):
    data_as_of = now()
    effective = params.review_status in (None, "archived")
    basis = "current_effective_archives" if effective else "submitted_latest"
    review = ReviewStatusFilter(value=params.review_status) if params.review_status is not None else None
    roster_filters = [filter_type(value=value) for filter_type, value in (
        (DegreeFilter, params.degree), (YearFilter, params.grade), (MajorFilter, params.major),
    ) if value is not None]
    roster = _roster(session, scope_ids(session, user), roster_filters)
    specific_fields = type(params).model_fields.keys() - _AchievementListInput.model_fields.keys()
    filters = params.model_dump(include=specific_fields, exclude_none=True)
    keyword = params.keyword.casefold() if params.keyword else None
    bounds = params.date_bounds()
    matches = _search(session, user, category, roster, basis, review, keyword, bounds,
                      lambda form: all(form.get(key) == value for key, value in filters.items()))
    start = (params.page - 1) * params.page_size
    end = start + params.page_size
    page = matches[start:end]
    file_ids_by_submission = {
        row.Submission.id: tuple(dict.fromkeys(row.file_ids))
        for _, row in page if isinstance(row.file_ids, list)
    }
    files = _evidence_files(session, file_ids_by_submission)
    items = []
    for fields, row in page:
        sub = row.Submission
        student = roster[sub.student_id]
        items.append({
            **fields,
            "submission_id": sub.id,
            "version_id": row.version_id,
            "archive_id": row.archive_id,
            "student_id": sub.student_id,
            "student_name": student["student_name"],
            "degree": student["degree"],
            "grade": student["year"],
            "major": student["major"],
            "review_status": "archived" if effective else sub.status,
            "files": [
                file.model_dump() | {"download_url": base_url + file.download_url}
                for file_id in file_ids_by_submission.get(sub.id, ())
                if (file := files.get((sub.id, file_id))) is not None
            ],
        })
    label = "当前有效归档" if effective else "最新提交版本"
    pagination = Pagination(page=params.page, page_size=params.page_size, total=len(matches), has_more=end < len(matches))
    return {
        "status": "ok",
        "summary": f"{label}中有 {len(matches)} 条符合条件的{category.label}申报记录。",
        "data_as_of": data_as_of,
        "basis": basis,
        "items": items,
        "pagination": pagination.model_dump(),
    }


def _search(session, user, category, roster, basis, review, keyword, bounds, matches_form):
    matches = []
    for row in _versions(session, user, roster, basis, [category.kind], review):
        form = row.form if isinstance(row.form, dict) else {}
        if not matches_form(form):
            continue
        fields = category.project(form)
        if keyword and keyword not in fields["title"].casefold():
            continue
        record_date = fields[category.date_field]
        if bounds and (record_date is None or not bounds[0] <= record_date <= bounds[1]):
            continue
        matches.append((fields, row))

    matches.sort(key=lambda match: match[0][category.date_field] or "", reverse=True)
    return matches


def achievement_result(session, user, spec, scope, run_id, stamp, recomputed):
    category = next(cat for cat in ACHIEVEMENT_TOOLS.values() if cat.kind == spec.domain)
    roster = _query_roster(session, scope, spec.filters, False)
    filters = {item.field: item for item in spec.filters}
    title = filters.get("title")
    bounds = (spec.time_range.date_from, spec.time_range.date_to) if spec.time_range else None
    predicates = [item for item in spec.filters if item.field in category.fields]
    matches = _search(
        session, user, category, roster, spec.basis, filters.get("review_status"),
        title.value.casefold() if title else None, bounds,
        lambda form: all(_matches(form.get(item.field), item) for item in predicates),
    )
    start = (spec.page - 1) * spec.page_size
    page = matches[start:start + spec.page_size]
    ids = {row.Submission.id: tuple(dict.fromkeys(row.file_ids or [])) for _, row in page}
    files = _evidence_files(session, ids)
    items, sources = [], []
    effective = spec.basis == "current_effective_archives"
    for fields, row in page:
        sub = row.Submission
        links = EvidenceLinks(submission_url=f"/api/v1/submissions/{sub.id}",
                              portrait_url=f"/api/v1/students/{sub.student_id}/portrait")
        items.append(AchievementRecordItem(
            student_id=sub.student_id, student_name=roster[sub.student_id]["student_name"],
            submission_id=sub.id, version_id=row.version_id, version_number=row.number,
            archive_id=row.archive_id, review_status="archived" if effective else sub.status,
            title=fields.pop("title"), fields=fields, date_field=category.date_field,
            source_ids=[row.version_id], links=links,
        ))
        sources.append(EvidenceSource(
            source_id=row.version_id, kind=sub.kind, student_id=sub.student_id, submission_id=sub.id,
            version_id=row.version_id, version_number=row.number, archive_id=row.archive_id,
            snapshot_id=row.snapshot_id, decision_id=row.decision_id, archived_at=row.archived_at,
            simulation=bool(row.simulation), ai_job_id=row.ai_job_id, review_actor_type=row.actor_type,
            files=[files[sub.id, fid] for fid in ids[sub.id] if (sub.id, fid) in files],
            **links.model_dump(),
        ))
    count = len(matches)
    students = len({row.Submission.student_id for _, row in matches})
    metrics = []
    for suffix, value in (("record_count", count), ("student_count", students)):
        metric = METRIC_CATALOG[f"{spec.domain}_{suffix}"]
        metrics.append(MetricCard(key=metric.key, label=metric.label, unit=metric.unit, subject=metric.subject, value=value))
    summary = ResultSummary(
        metrics=metrics,
        headline=f"{category.label}共 {count} 条，涉及 {students} 名学生。",
        data_as_of=stamp, basis=spec.basis, scope_student_count=len(scope), scope_recomputed=recomputed,
        notice=f"按{category.date_label}筛选和排序，按申报记录计数，同一成果的多人申报分别计算。",
    )
    return ResultEnvelope(query_run_id=run_id, applied_query=spec, summary=summary, items=items, sources=sources,
                          pagination=Pagination(page=spec.page, page_size=spec.page_size, total=count,
                                                has_more=start + spec.page_size < count))
