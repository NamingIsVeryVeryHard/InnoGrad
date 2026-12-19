"""Shared achievement search for teacher chat and MCP."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Literal, Self, TypeGuard, cast

from pydantic import ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from ..db import User
from ..submissions.forms import submission_display_title
from .contract import (
    ISO_DATE_PATTERN,
    METRIC_CATALOG,
    AchievementDateField,
    AchievementDomain,
    AchievementQuerySpec,
    AchievementRecordItem,
    EvidenceLinks,
    EvidenceSource,
    MetricCard,
    MetricKey,
    Pagination,
    PatentStatus,
    QueryPatch,
    ResultEnvelope,
    ResultItem,
    ResultSummary,
    ReviewStatusFilter,
    StudentDegree,
    StudentSelection,
    StudentSummaryItem,
    TitleFilter,
    VisibleReviewStatus,
)
from .queries import (
    RosterEntry,
    VersionRow,
    evidence_files,
    form_date,
    matches_filter,
    query_roster,
    version_groups,
    visible_versions,
)

_Fields = dict[str, str | int | list[str] | None]
_Bounds = tuple[str, str]


@dataclass(frozen=True)
class _Match:
    rows: list[VersionRow]
    title: str
    record_date: str | None
    fields: _Fields

    @property
    def row(self) -> VersionRow:
        return self.rows[0]


def _is_names(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(
        isinstance(name, str) for name in cast(list[object], value)
    )


class _AchievementListInput(StudentSelection):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    year: int | None = Field(
        None, ge=1, le=9999, description="按成果日期筛选自然年，如 2026。"
    )
    date_from: Annotated[str, Field(pattern=ISO_DATE_PATTERN)] | None = Field(
        None, description="起始日期（含），与 date_to 同传，与 year 互斥。"
    )
    date_to: Annotated[str, Field(pattern=ISO_DATE_PATTERN)] | None = Field(
        None, description="结束日期（含），格式 YYYY-MM-DD。"
    )
    review_status: VisibleReviewStatus | None = Field(
        None,
        description="默认查询当前有效归档。指定未归档的审核状态时查询最新提交版本。",
    )
    degree: StudentDegree | None = None
    grade: str | None = Field(
        None, min_length=1, max_length=30, description="学生入学年级，如 2023级。"
    )
    major: str | None = Field(None, min_length=1, max_length=100)
    keyword: str | None = Field(
        None,
        min_length=1,
        max_length=300,
        description="成果名称包含的关键词，不区分大小写。",
    )
    page: int = Field(1, ge=1, le=500)
    page_size: int = Field(50, ge=1, le=100)

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.date_from is None and self.date_to is None:
            return self
        if self.date_from is None or self.date_to is None:
            raise ValueError("请同时提供 date_from 和 date_to。")
        if self.year is not None:
            raise ValueError("year 与日期范围只能选择一种。")
        if date.fromisoformat(self.date_from) > date.fromisoformat(self.date_to):
            raise ValueError("起始日期不能晚于结束日期。")
        return self

    def date_bounds(self) -> _Bounds | None:
        if self.year is not None:
            return f"{self.year:04}-01-01", f"{self.year:04}-12-31"
        if self.date_from is not None and self.date_to is not None:
            return self.date_from, self.date_to
        return None

    def to_spec(self) -> AchievementQuerySpec:
        category = _CATEGORY_BY_MODEL[type(self)]
        bounds = self.date_bounds()
        values: dict[str, object] = self.model_dump(
            exclude={
                "year",
                "date_from",
                "date_to",
                "page",
                "page_size",
                "all_students",
            },
            exclude_none=True,
        )
        fields = {"grade": "year", "keyword": "title"}
        return AchievementQuerySpec.model_validate(
            {
                "domain": category.kind,
                "page": self.page,
                "page_size": self.page_size,
                "basis": "current_effective_archives"
                if self.review_status in (None, "archived")
                else "submitted_latest",
                "time_range": {
                    "field": category.date_field,
                    "from": bounds[0],
                    "to": bounds[1],
                }
                if bounds
                else None,
                "filters": [
                    {"field": fields.get(key, key), "value": value}
                    for key, value in values.items()
                ],
            }
        )


class _PatentListInput(_AchievementListInput):
    patent_status: PatentStatus | None = Field(
        None,
        description="applied 已申请，preliminary 初审，published 已公开，granted 已授权。",
    )
    application_number: str | None = Field(
        None, min_length=1, max_length=100, description="专利申请号，精确匹配。"
    )


class _CopyrightListInput(_AchievementListInput):
    registration_status: Literal["unregistered", "applying", "registered"] | None = None
    registration_number: str | None = Field(
        None, min_length=1, max_length=64, description="登记号，精确匹配。"
    )


class _ProjectListInput(_AchievementListInput):
    student_role: Literal["lead", "core_member", "participant", "other"] | None = None


class _CompetitionListInput(_AchievementListInput):
    award_level: str | None = Field(
        None,
        min_length=1,
        max_length=200,
        description="精确匹配完整奖项，含层级和等次，例如 国家级一等奖、校级二等奖。教师指定完整奖项时必须传入。",
    )
    organizer: str | None = Field(
        None, min_length=1, max_length=300, description="主办方，精确匹配。"
    )


class _ExchangeListInput(_AchievementListInput):
    participation_mode: Literal["attend", "talk", "poster", "practice_task"] | None = (
        None
    )


@dataclass(frozen=True)
class _Category:
    model: type[_AchievementListInput]
    kind: AchievementDomain
    label: str
    date_field: AchievementDateField
    date_label: str
    fields: tuple[str, ...]
    count_fields: tuple[str, ...] = ()
    names_fields: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        return f"查询{self.label}"

    @property
    def description(self) -> str:
        return f"分页列出当前导师范围内的{self.label}申报。默认查询有效归档，按{self.date_label}筛选日期。"

    def project(self, form: Mapping[str, object]) -> _Fields:
        fields: _Fields = {}
        for key in (*self.fields, "title"):
            value = form.get(key)
            if isinstance(value, str):
                fields[key] = value
        fields["title"] = submission_display_title(self.kind, fields)
        fields[self.date_field] = form_date(form.get(self.date_field))
        for key in self.count_fields:
            value = form.get(key)
            if type(value) is int:
                fields[key] = value
        for key in self.names_fields:
            value = form.get(key)
            if _is_names(value):
                fields[key] = value
        return fields


ACHIEVEMENT_TOOLS: dict[str, _Category] = {
    "list_patents": _Category(
        _PatentListInput,
        "patent",
        "专利",
        "application_date",
        "申请日期",
        (
            "patent_type",
            "application_number",
            "applicant",
            "inventors",
            "patent_status",
            "publication_number",
            "publication_date",
            "grant_number",
            "grant_date",
        ),
        count_fields=("inventor_order",),
    ),
    "list_software_copyrights": _Category(
        _CopyrightListInput,
        "software_copyright",
        "软件著作权",
        "registration_date",
        "登记日期",
        (
            "software_name",
            "version",
            "development_work",
            "registration_status",
            "registration_number",
        ),
        names_fields=("copyright_holders",),
    ),
    "list_research_projects": _Category(
        _ProjectListInput,
        "research_project",
        "科研项目阶段成果",
        "completion_date",
        "阶段完成日期",
        ("project_name", "student_role", "role_description", "stage_deliverables"),
    ),
    "list_competitions": _Category(
        _CompetitionListInput,
        "competition",
        "竞赛与获奖",
        "award_date",
        "获奖日期",
        (
            "competition_name",
            "organizer",
            "award_level",
            "my_role",
            "proof_mode",
            "publicity_url",
        ),
        count_fields=("team_size",),
    ),
    "list_academic_exchanges": _Category(
        _ExchangeListInput,
        "exchange",
        "学术交流",
        "activity_date",
        "活动开始日期",
        (
            "activity_name",
            "end_date",
            "participation_mode",
            "location_or_organizer",
            "presentation_title",
            "practice_task_description",
            "participation_summary",
            "reference_url",
        ),
    ),
}


_CATEGORY_BY_MODEL: dict[type[_AchievementListInput], _Category] = {
    category.model: category for category in ACHIEVEMENT_TOOLS.values()
}


def _search(
    session: Session,
    user: User,
    category: _Category,
    roster: dict[str, RosterEntry],
    spec: AchievementQuerySpec,
) -> list[_Match]:
    review = next(
        (item for item in spec.filters if isinstance(item, ReviewStatusFilter)), None
    )
    keyword = next(
        (
            item.value.casefold()
            for item in spec.filters
            if isinstance(item, TitleFilter)
        ),
        None,
    )
    predicates = [item for item in spec.filters if item.field in category.fields]
    bounds = spec.time_range
    matches: list[_Match] = []
    rows = visible_versions(session, user, roster, spec.basis, [category.kind], review)
    for group in version_groups(rows, spec.basis):
        row = group[0]
        form = row.form if isinstance(row.form, dict) else {}
        if not all(matches_filter(form.get(item.field), item) for item in predicates):
            continue
        fields = category.project(form)
        title = cast(str, fields.pop("title"))
        if keyword and keyword not in title.casefold():
            continue
        record_date = cast(str | None, fields[category.date_field])
        if bounds and (
            record_date is None or not bounds.date_from <= record_date <= bounds.date_to
        ):
            continue
        matches.append(_Match(group, title, record_date, fields))

    matches.sort(key=lambda match: match.record_date or "", reverse=True)
    return matches


def achievement_result(
    session: Session,
    user: User,
    spec: AchievementQuerySpec,
    scope: list[str],
    run_id: str,
    stamp: str,
    recomputed: bool,
) -> ResultEnvelope:
    category = next(
        cat for cat in ACHIEVEMENT_TOOLS.values() if cat.kind == spec.domain
    )
    roster = query_roster(session, scope, spec.filters, False)
    matches = _search(session, user, category, roster, spec)
    by_student: dict[str, list[_Match]] = {}
    for match in matches:
        by_student.setdefault(match.row.Submission.student_id, []).append(match)

    start = (spec.page - 1) * spec.page_size
    end = start + spec.page_size
    items: list[ResultItem] = []
    sources: list[EvidenceSource] = []
    effective = spec.basis == "current_effective_archives"
    if spec.distinct_subject == "student":
        total = len(by_student)
        page: list[_Match] = []
        for student_id in list(by_student)[start:end]:
            records = by_student[student_id]
            page.extend(records)
            items.append(
                StudentSummaryItem(
                    **roster[student_id],
                    matched_record_count=len(records),
                    status_counts=Counter(
                        "archived" if effective else match.row.Submission.status
                        for match in records
                    ),
                    source_ids=[
                        row.version_id for match in records for row in match.rows
                    ],
                    links=EvidenceLinks(
                        portrait_url=f"/api/v1/students/{student_id}/portrait"
                    ),
                )
            )
    else:
        total = len(matches)
        page = matches[start:end]

    page_rows = [row for match in page for row in match.rows]
    ids = {
        row.Submission.id: tuple(dict.fromkeys(row.file_ids or [])) for row in page_rows
    }
    files = evidence_files(session, ids)
    for match in page:
        row = match.row
        sub = row.Submission
        links = EvidenceLinks(
            submission_url=f"/api/v1/submissions/{sub.id}",
            portrait_url=f"/api/v1/students/{sub.student_id}/portrait",
        )
        if spec.distinct_subject == "achievement_record":
            student = roster[sub.student_id]
            items.append(
                AchievementRecordItem(
                    student_id=sub.student_id,
                    student_name=student["student_name"],
                    degree=student["degree"],
                    major=student["major"],
                    year=student["year"],
                    submission_id=sub.id,
                    version_id=row.version_id,
                    version_number=row.number,
                    archive_id=row.archive_id,
                    review_status="archived"
                    if effective
                    else cast(VisibleReviewStatus, sub.status),
                    title=match.title,
                    fields=match.fields,
                    date_field=category.date_field,
                    source_ids=[source.version_id for source in match.rows],
                    links=links,
                )
            )
    for row in page_rows:
        sub = row.Submission
        sources.append(
            EvidenceSource(
                source_id=row.version_id,
                kind=category.kind,
                student_id=sub.student_id,
                submission_id=sub.id,
                version_id=row.version_id,
                version_number=row.number,
                archive_id=row.archive_id,
                snapshot_id=row.snapshot_id,
                decision_id=row.decision_id,
                archived_at=row.archived_at,
                simulation=bool(row.simulation),
                ai_job_id=row.ai_job_id,
                review_actor_type=row.actor_type,
                files=[
                    files[sub.id, fid] for fid in ids[sub.id] if (sub.id, fid) in files
                ],
                submission_url=f"/api/v1/submissions/{sub.id}",
                portrait_url=f"/api/v1/students/{sub.student_id}/portrait",
            )
        )
    count = len(matches)
    students = len(by_student)
    metrics: list[MetricCard] = []
    for suffix, value in (("record_count", count), ("student_count", students)):
        metric = METRIC_CATALOG[cast(MetricKey, f"{spec.domain}_{suffix}")]
        metrics.append(
            MetricCard(
                key=metric.key,
                label=metric.label,
                unit=metric.unit,
                subject=metric.subject,
                value=value,
                drilldown_patch=QueryPatch.model_validate(
                    {
                        "operation": "list",
                        "distinct_subject": metric.subject,
                        "page": 1,
                    }
                )
                if value
                else None,
            )
        )
    summary = ResultSummary(
        metrics=metrics,
        headline=f"{category.label}共 {count} 条，涉及 {students} 名学生。",
        data_as_of=stamp,
        basis=spec.basis,
        scope_student_count=len(scope),
        scope_recomputed=recomputed,
        notice=f"按{category.date_label}筛选和排序。"
        + (
            "同一学生的有效归档按成果标识去重，以最近一次归档为准。不同学生分别计数。"
            if effective
            else "按每份申报的最新提交版本计数。"
        ),
    )
    return ResultEnvelope(
        query_run_id=run_id,
        applied_query=spec,
        summary=summary,
        items=items,
        sources=sources,
        pagination=Pagination(
            page=spec.page, page_size=spec.page_size, total=total, has_more=end < total
        ),
    )
