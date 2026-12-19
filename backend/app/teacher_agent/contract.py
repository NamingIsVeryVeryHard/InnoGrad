"""Teacher-agent query, planner, evidence, and conversation contracts."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Final, Generic, Literal, Union, get_args

from typing_extensions import TypeVar
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_serializer, field_validator, model_validator


from ..harness import contracts

TeacherAgentError = contracts.TeacherAgentError
PlannerConfigError = contracts.PlannerConfigError
PlannerInvalidOutputError = contracts.PlannerInvalidOutputError
PlannerUnavailableError = contracts.PlannerUnavailableError
RetryablePlannerOutputError = contracts.RetryablePlannerOutputError


MCP_SERVER = "innograd_teacher"
MCP_QUERY_TOOL = "query_papers"
UNSUPPORTED_DOMAIN_MESSAGE = "当前对话暂不支持这类查询。"
SUBJECT_FIELDS = frozenset({"student_id", "student_name", "student_number"})

CONTRACT_SCHEMA_VERSION: Final[Literal["teacher-agent-result-1"]] = "teacher-agent-result-1"
ISO_DATE_PATTERN: Final[str] = r"^\d{4}-\d{2}-\d{2}$"

AchievementDomain = Literal["patent", "software_copyright", "research_project", "competition", "exchange"]
AchievementDateField = Literal["application_date", "registration_date", "completion_date", "award_date", "activity_date"]
PatentStatus = Literal["applied", "preliminary", "published", "granted"]
DomainName = Literal["paper", "scholarship", AchievementDomain]
QueryOperation = Literal["aggregate", "list", "portrait"]
QueryBasis = Literal["current_effective_archives", "submitted_latest"]

# Slice 1 paper enums (derived from existing main.py; `draft` & `period` are unrepresentable)
PublicationStatus = Literal["submitted", "accepted", "published"]
VisibleReviewStatus = Literal["pending_review", "returned", "approved", "archived"]
StudentDegree = Literal["博士", "硕士", "未标注"]
PUBLICATION_LABELS = {"submitted": "已投稿", "accepted": "已录用", "published": "已发表"}
REVIEW_LABELS = {"pending_review": "待审核", "returned": "已退回", "approved": "已通过", "archived": "已归档"}
ReviewActorType = Literal["human", "agent", "simulation"]

PaperExplicitDateField = Literal["submission_date", "acceptance_date", "publication_date"]
PaperTimeField = Literal[
    "status_date",
    "submission_date",
    "acceptance_date",
    "publication_date",
    "archived_at",
]

# Single authoritative status -> date key map (immune to stale dates copied by POST /updates)
PAPER_STATUS_DATE_FIELD: Final[dict[PublicationStatus, PaperExplicitDateField]] = {
    "submitted": "submission_date",
    "accepted": "acceptance_date",
    "published": "publication_date",
}

PaperGroupDimension = Literal["month", "publication_status", "review_status", "degree", "major"]
PaperGroupByField = Literal[PaperGroupDimension, "year", "stage"]
PaperDistinctSubject = Literal["paper_record", "student", "roster", "unmatched_students"]
AchievementDistinctSubject = Literal["achievement_record", "student"]
PaperSortKey = Literal["status_date", "archived_at", "student_name"]
PaperSortField = Literal[PaperSortKey, "year"]
IncludeOption = Literal["metrics", "items", "students", "portrait", "sources"]

# Slice 2 scholarship enums (contract frozen upfront; DB tables arrive in Slice 2 after #29)
ScholarshipTimeField = Literal["submitted_at", "campaign_year", "reviewed_at"]
ScholarshipApplicationStatus = Literal["pending_review", "returned", "approved", "archived", "rejected"]
ScholarshipGroupByField = Literal["award_name", "award_level", "application_status", "degree", "major", "year"]
ScholarshipDistinctSubject = Literal["applicant", "application", "award_application"]
ScholarshipSortField = Literal["submitted_at", "student_name", "year"]

MetricUnit = Literal["条", "人", "份", "项"]
MetricSubject = Literal["achievement_record", "paper_record", "student", "applicant", "application", "award_application"]
MetricKey = Literal[
    # Slice 1: Paper
    "paper_record_count",
    "paper_student_count",
    "paper_published_record_count",
    "paper_published_student_count",
    "paper_accepted_record_count",
    "paper_accepted_student_count",
    "paper_submitted_record_count",
    "paper_submitted_student_count",
    "patent_record_count", "patent_student_count",
    "software_copyright_record_count", "software_copyright_student_count",
    "research_project_record_count", "research_project_student_count",
    "competition_record_count", "competition_student_count",
    "exchange_record_count", "exchange_student_count",
    # Slice 2: Scholarship (5 frozen metrics)
    "applicant_count",
    "application_count",
    "award_application_count",
    "pending_review_count",
    "correction_required_count",
]


class _StrictModel(BaseModel):
    """Immutable strict contract model: forbids unknown keys and strips whitespace."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        populate_by_name=True,
    )


class MetricDefinition(_StrictModel):
    key: MetricKey
    domain: DomainName
    label: str
    unit: MetricUnit
    subject: MetricSubject
    definition: str


METRIC_CATALOG: Final[dict[MetricKey, MetricDefinition]] = {
    "paper_record_count": MetricDefinition(
        key="paper_record_count",
        domain="paper",
        label="论文申报记录数",
        unit="条",
        subject="paper_record",
        definition="有效归档按学生和成果标识去重，以最近一次归档为准。最新提交版本按申报记录计数。",
    ),
    "paper_student_count": MetricDefinition(
        key="paper_student_count",
        domain="paper",
        label="涉及学生人数",
        unit="人",
        subject="student",
        definition="至少命中一条论文申报记录的去重学生人数。",
    ),
    "paper_published_record_count": MetricDefinition(
        key="paper_published_record_count",
        domain="paper",
        label="已发表论文记录数",
        unit="条",
        subject="paper_record",
        definition="publication_status 为 published 的论文申报记录数。",
    ),
    "paper_published_student_count": MetricDefinition(
        key="paper_published_student_count",
        domain="paper",
        label="已发表涉及学生数",
        unit="人",
        subject="student",
        definition="至少有一条已发表论文记录的去重学生人数。",
    ),
    "paper_accepted_record_count": MetricDefinition(
        key="paper_accepted_record_count",
        domain="paper",
        label="已录用论文记录数",
        unit="条",
        subject="paper_record",
        definition="publication_status 为 accepted 的论文申报记录数。",
    ),
    "paper_accepted_student_count": MetricDefinition(
        key="paper_accepted_student_count",
        domain="paper",
        label="已录用涉及学生数",
        unit="人",
        subject="student",
        definition="至少有一条已录用论文记录的去重学生人数。",
    ),
    "paper_submitted_record_count": MetricDefinition(
        key="paper_submitted_record_count",
        domain="paper",
        label="已投稿论文记录数",
        unit="条",
        subject="paper_record",
        definition="publication_status 为 submitted 的论文申报记录数。",
    ),
    "paper_submitted_student_count": MetricDefinition(
        key="paper_submitted_student_count",
        domain="paper",
        label="已投稿涉及学生数",
        unit="人",
        subject="student",
        definition="至少有一条已投稿论文记录的去重学生人数。",
    ),
    "applicant_count": MetricDefinition(
        key="applicant_count",
        domain="scholarship",
        label="申请学生人数",
        unit="人",
        subject="applicant",
        definition="去重后的奖学金申请学生人数。",
    ),
    "application_count": MetricDefinition(
        key="application_count",
        domain="scholarship",
        label="申请记录总份数",
        unit="份",
        subject="application",
        definition="奖学金申请记录总份数。",
    ),
    "award_application_count": MetricDefinition(
        key="award_application_count",
        domain="scholarship",
        label="学生-奖项申报关系数",
        unit="项",
        subject="award_application",
        definition="学生与奖项的多对多申报关系展开总数。",
    ),
    "pending_review_count": MetricDefinition(
        key="pending_review_count",
        domain="scholarship",
        label="待审核申请数",
        unit="份",
        subject="application",
        definition="当前状态为待审（pending_review）的申请记录数。",
    ),
    "correction_required_count": MetricDefinition(
        key="correction_required_count",
        domain="scholarship",
        label="待补正申请数",
        unit="份",
        subject="application",
        definition="当前状态为待补正（returned）的申请记录数。",
    ),
}


_ACHIEVEMENT_LABELS: dict[AchievementDomain, str] = {
    "patent": "专利",
    "software_copyright": "软著",
    "research_project": "科研项目",
    "competition": "竞赛",
    "exchange": "学术交流",
}

for domain, label in _ACHIEVEMENT_LABELS.items():
    for suffix, subject, unit, description in (
        ("record_count", "achievement_record", "条", "申报记录数"),
        ("student_count", "student", "人", "去重学生数"),
    ):
        key = f"{domain}_{suffix}"
        METRIC_CATALOG[key] = MetricDefinition(key=key, domain=domain, label=label + description,
                                               unit=unit, subject=subject, definition=f"筛选后的{label}{description}。")


def _check_op_shape(operator: str, value: Any) -> None:
    if operator == "in":
        if not isinstance(value, list) or not (1 <= len(value) <= 50):
            raise ValueError("operator 'in' requires a non-empty list of up to 50 values")
    elif isinstance(value, list):
        raise ValueError(f"operator '{operator}' requires a scalar value")


def year_aliases(value: str) -> tuple[str, ...]:
    """年级筛选兼容带「级」和只存年份的档案，分组统一使用第一项。"""
    value = value.strip()
    year = value.removesuffix("级")
    if len(year) == 4 and year.isdigit():
        return f"{year}级", year
    return (value,)


# --- Discriminated Typed Filters (Zero Hand-Synced Allowlists) ---


class PublicationStatusFilter(_StrictModel):
    field: Literal["publication_status"] = "publication_status"
    operator: Literal["eq", "neq", "in"] = "eq"
    value: PublicationStatus | list[PublicationStatus]

    @model_validator(mode="after")
    def _shape(self) -> PublicationStatusFilter:
        _check_op_shape(self.operator, self.value)
        return self


class ReviewStatusFilter(_StrictModel):
    field: Literal["review_status"] = "review_status"
    operator: Literal["eq", "in"] = "eq"
    value: VisibleReviewStatus | list[VisibleReviewStatus]

    @model_validator(mode="after")
    def _shape(self) -> ReviewStatusFilter:
        _check_op_shape(self.operator, self.value)
        return self

    def requires_submitted_latest(self) -> bool:
        statuses = self.value if isinstance(self.value, list) else [self.value]
        return any(status != "archived" for status in statuses)


class StudentSelection(_StrictModel):
    student_id: str | None = Field(default=None, min_length=1, max_length=64, description="学生 ID，精确匹配。")
    student_name: str | None = Field(default=None, min_length=1, max_length=100, description="学生姓名，同名时请确认身份。")
    student_number: str | None = Field(default=None, min_length=1, max_length=100, description="学号，精确匹配。")
    all_students: bool = Field(default=False, strict=True, description="仅查询全体学生时使用。比较指定学生请逐人查询。")

    @model_validator(mode="after")
    def _one_scope(self):
        if len(self.selection()) + self.all_students > 1:
            raise ValueError("只能指定一种学生筛选条件")
        return self

    def selection(self):
        return self.model_dump(include=SUBJECT_FIELDS, exclude_none=True)


class StudentIdFilter(_StrictModel):
    field: Literal["student_id"] = "student_id"
    operator: Literal["eq", "in"] = "eq"
    value: Annotated[str, Field(min_length=1, max_length=64)] | list[Annotated[str, Field(min_length=1, max_length=64)]]

    @model_validator(mode="after")
    def _shape(self) -> StudentIdFilter:
        _check_op_shape(self.operator, self.value)
        return self


class StudentNameFilter(_StrictModel):
    field: Literal["student_name"] = "student_name"
    operator: Literal["eq", "contains"] = "contains"
    value: str = Field(min_length=1, max_length=100)


class StudentNumberFilter(_StrictModel):
    field: Literal["student_number"] = "student_number"
    operator: Literal["eq", "contains"] = "eq"
    value: str = Field(min_length=1, max_length=100)


class _EnrollmentFilter(_StrictModel):
    operator: Literal["eq", "in"] = "eq"
    value: Annotated[str, Field(min_length=1, max_length=30)] | list[Annotated[str, Field(min_length=1, max_length=30)]] = Field(
        description="仅限学生入学年级。成果发生日期只由 time_range 表达，两者独立。"
    )

    @field_validator("value", mode="after")
    @classmethod
    def _norm(cls, v: str | list[str]) -> str | list[str]:
        return [year_aliases(x)[0] for x in v] if isinstance(v, list) else year_aliases(v)[0]

    @model_validator(mode="after")
    def _shape(self) -> _EnrollmentFilter:
        _check_op_shape(self.operator, self.value)
        return self


class YearFilter(_EnrollmentFilter):
    field: Literal["year"] = "year"


class GradeFilter(_EnrollmentFilter):
    field: Literal["grade"] = "grade"


class DegreeFilter(_StrictModel):
    field: Literal["degree"] = "degree"
    operator: Literal["eq", "in"] = "eq"
    value: StudentDegree | list[StudentDegree]

    @model_validator(mode="after")
    def _shape(self) -> DegreeFilter:
        _check_op_shape(self.operator, self.value)
        return self


class MajorFilter(_StrictModel):
    field: Literal["major"] = "major"
    operator: Literal["eq", "in", "contains"] = "eq"
    value: Annotated[str, Field(min_length=1, max_length=100)] | list[Annotated[str, Field(min_length=1, max_length=100)]]

    @model_validator(mode="after")
    def _shape(self) -> MajorFilter:
        _check_op_shape(self.operator, self.value)
        return self


class DirectionFilter(_StrictModel):
    field: Literal["direction"] = "direction"
    operator: Literal["eq", "contains"] = "contains"
    value: str = Field(min_length=1, max_length=200)


class StageFilter(_StrictModel):
    field: Literal["stage"] = "stage"
    operator: Literal["eq", "in"] = "eq"
    value: Annotated[str, Field(min_length=1, max_length=60)] | list[Annotated[str, Field(min_length=1, max_length=60)]]

    @model_validator(mode="after")
    def _shape(self) -> StageFilter:
        _check_op_shape(self.operator, self.value)
        return self


class JournalFilter(_StrictModel):
    field: Literal["journal"] = "journal"
    operator: Literal["eq", "contains"] = "contains"
    value: str = Field(min_length=1, max_length=200)


class TitleFilter(_StrictModel):
    field: Literal["title"] = "title"
    operator: Literal["contains"] = "contains"
    value: str = Field(min_length=1, max_length=300)


class HasDoiFilter(_StrictModel):
    field: Literal["has_doi"] = "has_doi"
    operator: Literal["eq"] = "eq"
    value: bool


class SimulationFilter(_StrictModel):
    field: Literal["simulation"] = "simulation"
    operator: Literal["eq"] = "eq"
    value: bool


_Enrollment = TypeVar("_Enrollment", YearFilter, GradeFilter)
PaperFilterWith = Annotated[
    Union[
        PublicationStatusFilter,
        ReviewStatusFilter,
        StudentIdFilter,
        StudentNameFilter,
        StudentNumberFilter,
        _Enrollment,
        DegreeFilter,
        MajorFilter,
        DirectionFilter,
        StageFilter,
        JournalFilter,
        TitleFilter,
        HasDoiFilter,
        SimulationFilter,
    ],
    Field(discriminator="field"),
]


PaperFilter = PaperFilterWith[YearFilter]


# Slice 2 scholarship filters (reserved without premature DB tables)
class CampaignYearFilter(_StrictModel):
    field: Literal["campaign_year"] = "campaign_year"
    operator: Literal["eq", "in"] = "eq"
    value: Annotated[str, Field(min_length=4, max_length=30)] | list[Annotated[str, Field(min_length=4, max_length=30)]]

    @model_validator(mode="after")
    def _shape(self) -> CampaignYearFilter:
        _check_op_shape(self.operator, self.value)
        return self


class AwardNameFilter(_StrictModel):
    field: Literal["award_name"] = "award_name"
    operator: Literal["eq", "in", "contains"] = "eq"
    value: Annotated[str, Field(min_length=1, max_length=120)] | list[Annotated[str, Field(min_length=1, max_length=120)]]

    @model_validator(mode="after")
    def _shape(self) -> AwardNameFilter:
        _check_op_shape(self.operator, self.value)
        return self


class AwardLevelFilter(_StrictModel):
    field: Literal["award_level"] = "award_level"
    operator: Literal["eq", "in"] = "eq"
    value: Annotated[str, Field(min_length=1, max_length=200)] | list[Annotated[str, Field(min_length=1, max_length=200)]]

    @model_validator(mode="after")
    def _shape(self) -> AwardLevelFilter:
        _check_op_shape(self.operator, self.value)
        return self


class ApplicationStatusFilter(_StrictModel):
    field: Literal["application_status"] = "application_status"
    operator: Literal["eq", "in"] = "eq"
    value: ScholarshipApplicationStatus | list[ScholarshipApplicationStatus]

    @model_validator(mode="after")
    def _shape(self) -> ApplicationStatusFilter:
        _check_op_shape(self.operator, self.value)
        return self


ScholarshipFilter = Annotated[
    Union[
        CampaignYearFilter,
        AwardNameFilter,
        AwardLevelFilter,
        ApplicationStatusFilter,
        StudentIdFilter,
        StudentNameFilter,
        StudentNumberFilter,
        YearFilter,
        DegreeFilter,
        MajorFilter,
    ],
    Field(discriminator="field"),
]

class PatentStatusFilter(_StrictModel):
    field: Literal["patent_status"] = "patent_status"
    operator: Literal["eq"] = "eq"
    value: PatentStatus


class ApplicationNumberFilter(_StrictModel):
    field: Literal["application_number"] = "application_number"
    operator: Literal["eq"] = "eq"
    value: str = Field(min_length=1, max_length=100)


class RegistrationNumberFilter(_StrictModel):
    field: Literal["registration_number"] = "registration_number"
    operator: Literal["eq"] = "eq"
    value: str = Field(min_length=1, max_length=64)


class OrganizerFilter(_StrictModel):
    field: Literal["organizer"] = "organizer"
    operator: Literal["eq"] = "eq"
    value: str = Field(min_length=1, max_length=300)


class RegistrationStatusFilter(_StrictModel):
    field: Literal["registration_status"] = "registration_status"
    operator: Literal["eq"] = "eq"
    value: Literal["unregistered", "applying", "registered"]


class StudentRoleFilter(_StrictModel):
    field: Literal["student_role"] = "student_role"
    operator: Literal["eq"] = "eq"
    value: Literal["lead", "core_member", "participant", "other"]


class ParticipationModeFilter(_StrictModel):
    field: Literal["participation_mode"] = "participation_mode"
    operator: Literal["eq"] = "eq"
    value: Literal["attend", "talk", "poster", "practice_task"]


QueryFilter = Annotated[
    Union[
        PatentStatusFilter, ApplicationNumberFilter,
        RegistrationStatusFilter, RegistrationNumberFilter, OrganizerFilter, StudentRoleFilter, ParticipationModeFilter,
        PublicationStatusFilter,
        ReviewStatusFilter,
        StudentIdFilter,
        StudentNameFilter,
        StudentNumberFilter,
        YearFilter,
        DegreeFilter,
        MajorFilter,
        DirectionFilter,
        StageFilter,
        JournalFilter,
        TitleFilter,
        HasDoiFilter,
        SimulationFilter,
        CampaignYearFilter,
        AwardNameFilter,
        AwardLevelFilter,
        ApplicationStatusFilter,
    ],
    Field(discriminator="field"),
]


def _extract_filter_fields(annotated_union: Any) -> frozenset[str]:
    union_type = get_args(annotated_union)[0]
    fields: set[str] = set()
    for model in get_args(union_type):
        lit_args = get_args(model.model_fields["field"].annotation)
        name = lit_args[0] if lit_args else model.model_fields["field"].default
        assert isinstance(name, str) and name
        fields.add(name)
    return frozenset(fields)


# Derived once from union types — zero hand-synced allowlists!
PAPER_FILTER_FIELDS: Final[frozenset[str]] = _extract_filter_fields(PaperFilter)
SCHOLARSHIP_FILTER_FIELDS: Final[frozenset[str]] = _extract_filter_fields(ScholarshipFilter)
ALL_FILTER_FIELDS: Final[frozenset[str]] = _extract_filter_fields(QueryFilter)


# --- Time Range, Sort & QuerySpec ---


class _DateRangeBase(_StrictModel):
    date_from: str = Field(alias="from", pattern=ISO_DATE_PATTERN)
    date_to: str = Field(alias="to", pattern=ISO_DATE_PATTERN)

    @model_validator(mode="after")
    def _chronological(self) -> _DateRangeBase:
        if date.fromisoformat(self.date_from) > date.fromisoformat(self.date_to):
            raise ValueError("'from' date must be <= 'to' date")
        return self


class PaperTimeRange(_DateRangeBase):
    field: PaperTimeField = "status_date"


class ScholarshipTimeRange(_DateRangeBase):
    field: ScholarshipTimeField = "submitted_at"


class PaperSort(_StrictModel):
    field: PaperSortField = "status_date"
    direction: Literal["asc", "desc"] = "desc"


class ScholarshipSort(_StrictModel):
    field: ScholarshipSortField = "submitted_at"
    direction: Literal["asc", "desc"] = "desc"


class PaperQueryOptions(_StrictModel):
    domain: Literal["paper"] = "paper"
    operation: QueryOperation = "aggregate"
    basis: QueryBasis = "current_effective_archives"
    time_range: PaperTimeRange | None = None
    distinct_subject: PaperDistinctSubject = "paper_record"
    include: list[IncludeOption] = Field(default_factory=lambda: ["metrics", "items", "sources"], max_length=5)
    page: int = Field(default=1, ge=1, le=500)
    page_size: int = Field(default=50, ge=1, le=100)


class PaperQuerySpec(PaperQueryOptions):
    filters: list[PaperFilter] = Field(default_factory=list, max_length=16)
    group_by: list[PaperGroupByField] = Field(default_factory=list, max_length=2)
    sort: PaperSort = Field(default_factory=PaperSort)

    @model_validator(mode="after")
    def _invariants(self) -> PaperQuerySpec:
        seen: set[str] = set()
        has_student_selector = False
        for flt in self.filters:
            if flt.field in seen:
                raise ValueError(f"duplicate filter field '{flt.field}'; use operator 'in'")
            seen.add(flt.field)
            if flt.field in SUBJECT_FIELDS:
                has_student_selector = True
            if isinstance(flt, ReviewStatusFilter) and flt.requires_submitted_latest() and self.basis == "current_effective_archives":
                raise ValueError("Unarchived records require submitted_latest")
        if self.time_range and self.time_range.field == "archived_at" and self.basis != "current_effective_archives":
            raise ValueError("time_range.field='archived_at' requires basis='current_effective_archives'")
        if "month" in self.group_by and not self.time_range:
            raise ValueError("按月统计请指定年份或日期范围。")
        if len(set(self.group_by)) != len(self.group_by):
            raise ValueError("group_by must not contain duplicates")
        if len(set(self.include)) != len(self.include):
            raise ValueError("include must not contain duplicates")
        if self.operation == "portrait":
            if not has_student_selector:
                raise ValueError("operation='portrait' requires a student_id, student_name, or student_number filter")
            if self.group_by:
                raise ValueError("operation='portrait' does not support group_by")
        return self


class ScholarshipFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)

    period: str | None = Field(default=None, min_length=1, max_length=80, exclude_if=lambda value: value is None,
                               description="批次标识原值，精确匹配。学年格式 YYYY-YYYY，不附加“批次”等说明文字。")
    task_id: str | None = Field(default=None, min_length=1, max_length=36, description="任务 ID，显式传 null 查询未关联任务的申请。")
    title: str | None = Field(default=None, min_length=1, max_length=200, description="学生提交的申请标题，精确匹配。显式传 null 查询缺失标题的申请。")
    keyword: str | None = Field(default=None, min_length=1, max_length=200, exclude_if=lambda value: value is None,
                                description="申请标题或任务标题包含的关键词。")
    review_status: VisibleReviewStatus | None = Field(
        default=None, exclude_if=lambda value: value is None, description="按申请当前审核状态筛选，省略时查询所有已提交申请。")
    degree: StudentDegree | None = Field(default=None, description="学生学位，显式传 null 查询空白学位。")
    grade: str | None = Field(default=None, min_length=1, max_length=30, description="学生入学年级，如 2023级，显式传 null 查询空白年级。")
    major: str | None = Field(default=None, min_length=1, max_length=100, description="学生专业，显式传 null 查询空白专业。")


ScholarshipGroup = Literal["review_status", "task", "title", "degree", "grade", "major"]


class ScholarshipQuerySpec(_StrictModel):
    source: Literal["reserved", "applications"] = "reserved"
    application_filters: ScholarshipFilters = Field(default_factory=ScholarshipFilters)
    application_group: ScholarshipGroup | None = None
    domain: Literal["scholarship"] = "scholarship"
    operation: QueryOperation = "aggregate"
    basis: QueryBasis = "submitted_latest"
    time_range: ScholarshipTimeRange | None = None
    filters: list[ScholarshipFilter] = Field(default_factory=list, max_length=16)
    group_by: list[ScholarshipGroupByField] = Field(default_factory=list, max_length=2)
    distinct_subject: ScholarshipDistinctSubject = "application"
    include: list[IncludeOption] = Field(default_factory=lambda: ["metrics", "items", "sources"], max_length=5)
    sort: ScholarshipSort = Field(default_factory=ScholarshipSort)
    page: int = Field(default=1, ge=1, le=500)
    page_size: int = Field(default=50, ge=1, le=100)

    @field_serializer("application_filters")
    def _explicit_filters(self, filters: ScholarshipFilters) -> dict[str, str | None]:
        return filters.model_dump(exclude_unset=True)

    @model_validator(mode="after")
    def _application_query(self):
        if self.source == "applications" and (
            self.basis != "submitted_latest" or self.operation == "portrait" or self.time_range or self.group_by
            or self.distinct_subject == "award_application" or any(f.field not in SUBJECT_FIELDS for f in self.filters)
            or "portrait" in self.include or len(set(self.include)) != len(self.include)
        ):
            raise ValueError("Unsupported scholarship application query")
        return self


ACHIEVEMENT_FIELDS = {
    "patent": ("application_date", "patent_status"),
    "software_copyright": ("registration_date", "registration_status"),
    "research_project": ("completion_date", "student_role"),
    "competition": ("award_date", "award_level"),
    "exchange": ("activity_date", "participation_mode"),
}


class AchievementTimeRange(_DateRangeBase):
    field: AchievementDateField


class AchievementQuerySpec(_StrictModel):
    domain: AchievementDomain
    operation: Literal["list", "aggregate"] = "list"
    distinct_subject: AchievementDistinctSubject = "achievement_record"
    basis: QueryBasis = "current_effective_archives"
    time_range: AchievementTimeRange | None = None
    filters: list[QueryFilter] = Field(default_factory=list, max_length=16)
    page: int = Field(default=1, ge=1, le=500)
    page_size: int = Field(default=50, ge=1, le=100)

    @model_validator(mode="after")
    def _compatible(self):
        date_field, specific = ACHIEVEMENT_FIELDS[self.domain]
        if self.time_range and self.time_range.field != date_field:
            raise ValueError(f"Use {date_field} for {self.domain}")
        allowed = {*SUBJECT_FIELDS, "degree", "major", "year", "review_status", "title", specific}
        if self.domain == "competition":
            allowed.add("organizer")
        if self.domain == "software_copyright":
            allowed.add("registration_number")
        if self.domain == "patent":
            allowed.add("application_number")
        for item in self.filters:
            if item.field not in allowed:
                raise ValueError(f"Invalid filter for {self.domain}")
            if isinstance(item, ReviewStatusFilter) and item.requires_submitted_latest() and self.basis != "submitted_latest":
                raise ValueError("Unarchived records require submitted_latest")
        if len({item.field for item in self.filters}) != len(self.filters):
            raise ValueError("Duplicate achievement filter")
        return self


QuerySpec = Annotated[Union[PaperQuerySpec, ScholarshipQuerySpec, AchievementQuerySpec], Field(discriminator="domain")]
QuerySpecAdapter: Final[TypeAdapter[QuerySpec]] = TypeAdapter(QuerySpec)


def validate_query_spec(raw: Any) -> QuerySpec:
    return QuerySpecAdapter.validate_python(raw)




class QueryPatch(_StrictModel):
    """Single algebraic delta shared by UI metric cards / filter chips AND NL follow-ups."""

    operation: QueryOperation | None = None
    basis: QueryBasis | None = None
    time_range: PaperTimeRange | ScholarshipTimeRange | AchievementTimeRange | None = None
    clear_time_range: bool = False
    set_filters: list[QueryFilter] = Field(default_factory=list, max_length=16)
    application_filters: dict[str, str | None] | None = Field(
        default=None, exclude_if=lambda filters: filters is None,
        description="整体替换奖学金申请筛选条件。空对象清除筛选，字段值为 null 时保留空值匹配。",
    )
    remove_filter_fields: list[str] = Field(default_factory=list, max_length=16)
    group_by: list[PaperGroupByField | ScholarshipGroupByField] | None = None
    distinct_subject: PaperDistinctSubject | ScholarshipDistinctSubject | AchievementDistinctSubject | None = None
    include: list[IncludeOption] | None = None
    sort: PaperSort | ScholarshipSort | None = None
    page: int | None = Field(default=None, ge=1, le=500)
    page_size: int | None = Field(default=None, ge=1, le=100)
    reset_page: bool = True

    @field_validator("remove_filter_fields", mode="after")
    @classmethod
    def _validate_remove_fields(cls, fields: list[str]) -> list[str]:
        unknown = [f for f in fields if f not in ALL_FILTER_FIELDS]
        if unknown:
            raise ValueError(f"unknown filter fields in remove_filter_fields: {unknown}")
        return list(dict.fromkeys(fields))


def apply_patch(previous: QuerySpec, patch: QueryPatch) -> QuerySpec:
    """Remove filters, upsert replacements, and validate the merged query in its original domain."""
    allowed = PAPER_FILTER_FIELDS if previous.domain == "paper" else SCHOLARSHIP_FILTER_FIELDS
    if isinstance(previous, AchievementQuerySpec):
        allowed = ALL_FILTER_FIELDS
    for field in patch.remove_filter_fields:
        if field not in allowed:
            raise ValueError(f"cannot remove filter '{field}' from a {previous.domain} query")

    original_filters = {predicate.field: predicate for predicate in previous.filters}
    filters = original_filters.copy()
    for field in patch.remove_filter_fields:
        filters.pop(field, None)
    for predicate in patch.set_filters:
        filters[predicate.field] = predicate

    data = previous.model_dump()
    changes = patch.model_dump(
        include={"operation", "basis", "time_range", "group_by", "distinct_subject", "include", "sort"},
        exclude_none=True,
        exclude_unset=True,
    )
    if patch.application_filters is not None:
        if not isinstance(previous, ScholarshipQuerySpec) or previous.source != "applications":
            raise ValueError("application_filters requires a scholarship application query")
        changes["application_filters"] = patch.application_filters
    if isinstance(previous, ScholarshipQuerySpec) and previous.source == "applications" and patch.operation == "list":
        changes["application_group"] = None
    if patch.clear_time_range:
        changes["time_range"] = None
    review_status = filters.get("review_status")
    if (
        patch.basis is None
        and isinstance(review_status, ReviewStatusFilter)
        and review_status in patch.set_filters
        and review_status.requires_submitted_latest()
    ):
        changes["basis"] = "submitted_latest"

    data.update(changes)
    data["filters"] = [predicate.model_dump() for predicate in filters.values()]
    if patch.page_size is not None:
        data["page_size"] = patch.page_size
    if patch.page is not None:
        data["page"] = patch.page
    result = validate_query_spec(data)
    if patch.page is None and patch.reset_page and previous.page != 1:
        if ("application_filters" in changes and result.application_filters.model_fields_set
                != previous.application_filters.model_fields_set):
            return result.model_copy(update={"page": 1})
        if filters != original_filters or any(getattr(result, field) != getattr(previous, field) for field in changes):
            return result.model_copy(update={"page": 1})
    return result


# --- ResultEnvelope & Evidence Provenance ---


class EvidenceFile(_StrictModel):
    """Public downloadable attachment metadata exposed to authorized teachers."""

    file_id: str
    name: str
    media_type: str
    size: int = Field(ge=0)
    sha256: str = Field(min_length=64, max_length=64)
    download_url: str = Field(pattern=r"^/api/v1/files/[A-Za-z0-9-]+/download$")


class EvidenceLinks(_StrictModel):
    portrait_url: str = Field(pattern=r"^/api/v1/students/[A-Za-z0-9-]+/portrait$")
    submission_url: str | None = Field(default=None, pattern=r"^/api/v1/submissions/[A-Za-z0-9-]+$")


class FieldPointer(_StrictModel):
    """JSON Pointer trace matching `portraits.py` `/form/<field>` provenance."""

    field: str
    pointer: str = Field(pattern=r"^/form/[A-Za-z0-9_/-]+$")
    value: str
    verification: Literal[
        "human_approved_submission",
        "agent_approved_submission",
        "simulated_approved_submission",
        "submitted_unarchived_version",
    ]


class EvidenceSource(_StrictModel):
    source_id: str
    kind: Literal["paper", "annual", "scholarship", AchievementDomain]
    student_id: str
    submission_id: str
    version_id: str
    version_number: int = Field(ge=1)
    archive_id: str | None = None
    snapshot_id: str | None = None
    decision_id: str | None = None
    review_actor_type: ReviewActorType | None = None
    ai_job_id: str | None = None
    archived_at: str | None = None
    simulation: bool = False
    field_pointers: list[FieldPointer] = Field(default_factory=list)
    files: list[EvidenceFile] = Field(default_factory=list)
    submission_url: str = Field(pattern=r"^/api/v1/submissions/[A-Za-z0-9-]+$")
    portrait_url: str = Field(pattern=r"^/api/v1/students/[A-Za-z0-9-]+/portrait$")


class MetricCard(_StrictModel):
    """KPI card with ONE canonical drill-down action (`drilldown_patch`)."""

    key: MetricKey
    label: str
    value: int = Field(ge=0)
    unit: MetricUnit
    subject: MetricSubject
    group_key: dict[str, str] | None = None
    drilldown_patch: QueryPatch | None = None


class ScholarshipTaskCount(_StrictModel):
    task_id: str | None
    task_title: str | None
    record_count: int = Field(ge=1)


class BreakdownRow(_StrictModel):
    group_key: dict[str, str | None]
    tasks: list[ScholarshipTaskCount] = Field(default_factory=list, exclude_if=lambda tasks: not tasks)
    label: str
    record_count: int = Field(ge=0)
    student_count: int = Field(ge=0)
    drilldown_patch: QueryPatch | None = None


class ResultSummary(_StrictModel):
    headline: str
    metrics: list[MetricCard] = Field(default_factory=list)
    breakdown: list[BreakdownRow] = Field(default_factory=list)
    data_as_of: str
    basis: QueryBasis
    scope_student_count: int = Field(ge=0)
    scope_recomputed: bool = False
    notice: str


class PaperAuthor(_StrictModel):
    name: str
    order: int = Field(ge=1)
    is_self: bool = False


class PaperRecordItem(_StrictModel):
    item_kind: Literal["paper_record"] = "paper_record"
    submission_id: str
    version_id: str
    version_number: int = Field(ge=1)
    archive_id: str | None = None
    student_id: str
    student_name: str
    student_number: str
    year: str
    degree: StudentDegree
    major: str
    direction: str
    stage: str
    title: str
    publication_status: PublicationStatus
    status_date: str | None = Field(default=None, pattern=ISO_DATE_PATTERN)
    submission_date: str | None = Field(default=None, pattern=ISO_DATE_PATTERN)
    acceptance_date: str | None = Field(default=None, pattern=ISO_DATE_PATTERN)
    publication_date: str | None = Field(default=None, pattern=ISO_DATE_PATTERN)
    journal: str = ""
    doi: str = ""
    article_url: str = ""
    authors: list[PaperAuthor] = Field(default_factory=list)
    author_order: int | None = Field(default=None, ge=1)
    author_identity: str = ""
    external_article_key: str = ""
    contribution: str = ""
    review_status: VisibleReviewStatus
    review_actor_type: ReviewActorType | None = None
    archived_at: str | None = None
    simulation: bool = False
    source_ids: list[str] = Field(min_length=1)
    links: EvidenceLinks


class StudentSummaryItem(_StrictModel):
    item_kind: Literal["student_summary"] = "student_summary"
    student_id: str
    student_name: str
    student_number: str
    year: str
    degree: StudentDegree
    major: str
    direction: str
    stage: str
    matched_record_count: int = Field(ge=0)
    applications: list[ScholarshipRecordItem] = Field(default_factory=list, exclude_if=lambda rows: not rows)
    status_counts: dict[str, int] = Field(default_factory=dict)
    latest_status_date: str | None = Field(default=None, pattern=ISO_DATE_PATTERN)
    source_ids: list[str]

    @model_validator(mode="after")
    def _match_sources(self) -> StudentSummaryItem:
        if bool(self.source_ids) != bool(self.matched_record_count):
            raise ValueError("student source references must agree with matched records")
        return self
    links: EvidenceLinks


class ScholarshipRecordItem(_StrictModel):
    item_kind: Literal["scholarship_record"] = "scholarship_record"
    application_id: str
    title: str | None = None
    task_id: str | None = None
    task_title: str | None = None
    total: float | None = None
    campaign_year: str
    year: str = ""
    award_names: list[str] = Field(default_factory=list)
    student_id: str
    student_name: str
    student_number: str
    degree: StudentDegree
    major: str
    application_status: ScholarshipApplicationStatus
    submitted_at: str
    source_ids: list[str] = Field(default_factory=list)
    links: EvidenceLinks


class AchievementRecordItem(_StrictModel):
    item_kind: Literal["achievement_record"] = "achievement_record"
    submission_id: str
    version_id: str
    version_number: int
    archive_id: str | None
    student_id: str
    student_name: str
    degree: str = ""
    major: str = ""
    year: str = ""
    title: str
    date_field: str
    review_status: VisibleReviewStatus
    fields: dict[str, str | int | list[str] | None]
    source_ids: list[str]
    links: EvidenceLinks


ResultItem = Annotated[
    Union[PaperRecordItem, StudentSummaryItem, ScholarshipRecordItem, AchievementRecordItem],
    Field(discriminator="item_kind"),
]


class PortraitPaperRecord(_StrictModel):
    """Hydrates `journal` and `doi` from `Version.snapshot['form']` alongside verified facts."""

    source_id: str
    archive_id: str
    snapshot_id: str | None = None
    submission_id: str
    version_id: str
    version_number: int = Field(ge=1)
    decision_id: str
    review_actor_type: ReviewActorType
    archived_at: str
    title: str
    publication_status: PublicationStatus
    status_date: str | None = Field(default=None, pattern=ISO_DATE_PATTERN)
    journal: str = ""
    doi: str = ""
    article_url: str = ""
    authors: list[PaperAuthor] = Field(default_factory=list)
    author_order: int | None = Field(default=None, ge=1)
    author_identity: str = ""
    external_article_key: str = ""
    contribution: str = ""
    simulation: bool = False
    field_pointers: list[FieldPointer] = Field(default_factory=list)
    files: list[EvidenceFile] = Field(default_factory=list)


class PortraitCounts(_StrictModel):
    paper_records: int = Field(ge=0)
    patent_records: int = Field(default=0, ge=0)
    annual_records: int = Field(ge=0)


class TeacherRef(_StrictModel):
    id: str
    name: str


class StudentPortraitPanel(_StrictModel):
    student_id: str
    student_name: str
    student_number: str
    year: str
    degree: StudentDegree
    major: str
    direction: str
    stage: str
    teachers: list[TeacherRef] = Field(default_factory=list)
    basis: Literal["current_effective_archives"] = "current_effective_archives"
    counts: PortraitCounts
    pending_snapshot_count: int = Field(default=0, ge=0)
    ability_assessment: Literal["待评价"] = "待评价"
    inferences: list[str] = Field(default_factory=list, max_length=0)
    records: list[PortraitPaperRecord] = Field(default_factory=list)
    portrait_url: str = Field(pattern=r"^/api/v1/students/[A-Za-z0-9-]+/portrait$")
    notice: str


class Pagination(_StrictModel):
    page: int = Field(ge=1)
    page_size: int = Field(ge=1, le=100)
    total: int = Field(ge=0)
    has_more: bool


class DisambiguationCandidate(_StrictModel):
    student_id: str
    student_name: str
    year: str
    degree: StudentDegree
    major: str


class ClarificationPrompt(_StrictModel):
    message: str
    suggestions: list[str] = Field(default_factory=list)
    student_candidates: list[DisambiguationCandidate] = Field(default_factory=list)
    selection_query: QuerySpec | None = Field(default=None, exclude_if=lambda value: value is None)


class ResultEnvelope(_StrictModel):
    schema_version: Literal["teacher-agent-result-1"] = CONTRACT_SCHEMA_VERSION
    conversation_id: str | None = None
    turn_id: str | None = None
    query_run_id: str | None = None
    status: Literal["ok", "clarification_needed", "unsupported_domain", "chat_reply"] = "ok"
    applied_query: QuerySpec | None = None
    summary: ResultSummary | None = None
    items: list[ResultItem] = Field(default_factory=list)
    portrait: StudentPortraitPanel | None = None
    pagination: Pagination | None = None
    sources: list[EvidenceSource] = Field(default_factory=list)
    clarification: ClarificationPrompt | None = None

    @model_validator(mode="after")
    def _enforce_invariants(self) -> ResultEnvelope:
        if self.status == "ok":
            if self.applied_query is None or self.summary is None or self.pagination is None or self.query_run_id is None:
                raise ValueError("status='ok' requires query_run_id, applied_query, summary, and pagination")
            src_ids = {s.source_id for s in self.sources}
            for item in self.items:
                missing = [sid for sid in item.source_ids if sid not in src_ids]
                if missing:
                    raise ValueError(f"item references unknown source_ids: {missing}")
            if self.portrait is not None:
                for rec in self.portrait.records:
                    if rec.source_id not in src_ids:
                        raise ValueError(f"portrait record references unknown source_id: {rec.source_id}")
        elif self.status != "chat_reply":
            if self.clarification is None:
                raise ValueError(f"status='{self.status}' requires clarification payload")
        return self


# --- Turn & Conversation I/O Models ---


class NaturalLanguageTurnInput(_StrictModel):
    context_run_id: str | None = Field(default=None, min_length=1, max_length=36)
    mode: Literal["natural_language"] = "natural_language"
    message: str = Field(min_length=1, max_length=2000)


class DrilldownPatchTurnInput(_StrictModel):
    mode: Literal["drilldown_patch"] = "drilldown_patch"
    parent_run_id: str | None = Field(default=None, min_length=1, max_length=36)
    patch: QueryPatch
    label: str = Field(default="", max_length=200)


class StructuredSpecTurnInput(_StrictModel):
    mode: Literal["structured_spec"] = "structured_spec"
    spec: QuerySpec
    label: str = Field(default="", max_length=200)


TurnInput = Annotated[
    Union[NaturalLanguageTurnInput, DrilldownPatchTurnInput, StructuredSpecTurnInput],
    Field(discriminator="mode"),
]


class CreateConversationRequest(_StrictModel):
    domain: DomainName = "paper"
    title: str | None = Field(default=None, min_length=1, max_length=200)


class TurnRequest(_StrictModel):
    expected_lock_version: int | None = Field(default=None, ge=0)
    input: TurnInput


class ConversationSummary(_StrictModel):
    id: str
    title: str
    active_domain: DomainName
    status: Literal["active", "archived"]
    turn_count: int = Field(ge=0)
    lock_version: int = Field(ge=0)
    created_at: str
    updated_at: str


RunRef = Annotated[str, Field(pattern=r"^r[1-9][0-9]*$", max_length=10)]
AnswerText = Annotated[str, Field(min_length=1, max_length=4000, pattern=r"^[^\x00-\x08\x0b\x0c\x0e-\x1f\x7f]*$")]
FieldName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=100)]


class TextBlock(_StrictModel):
    type: Literal["Text", "Inference"]
    text: AnswerText
    runs: list[RunRef] = Field(default_factory=list, max_length=16)


class FactBlock(_StrictModel):
    type: Literal["Fact"]
    run: RunRef
    metric: MetricKey | Literal["record_count", "student_count"]
    group_key: dict[str, str | None] | None = Field(default=None, min_length=1, max_length=12, exclude_if=lambda v: v is None)
    compare_run: RunRef | None = None
    operation: Literal["difference", "ratio"] | None = None

    @model_validator(mode="after")
    def _comparison(self) -> FactBlock:
        grouped = self.metric in ("record_count", "student_count")
        if grouped != (self.group_key is not None) or (grouped and self.compare_run):
            raise ValueError("group metrics require one group_key and cannot compare runs")
        if (self.compare_run is None) != (self.operation is None):
            raise ValueError("compare_run and operation must be supplied together")
        return self


class LayoutNode(_StrictModel):
    component: Literal["Column", "Row", "Grid", "Section", "Accordion", "Tabs"]
    children: list[AnswerNode] = Field(min_length=1, max_length=64)
    text: AnswerText | None = None


class TextNode(_StrictModel):
    component: Literal["Heading", "Text", "Followup"]
    text: AnswerText


class MetricNode(_StrictModel):
    component: Literal["Metric"]
    run: RunRef
    metric: MetricKey


class ChartNode(_StrictModel):
    component: Literal["BarChart", "LineChart", "DonutChart"]
    run: RunRef
    measure: Literal["record_count", "student_count"] = "record_count"
    dimension: FieldName | None = None


_TableComponent = TypeVar("_TableComponent", bound=Literal["DataTable", "RecordSearch"], default=Literal["DataTable"])


class TableNode(_StrictModel, Generic[_TableComponent]):
    component: _TableComponent
    run: RunRef
    fields: list[FieldName] = Field(min_length=1, max_length=32)


class SearchNode(TableNode[Literal["RecordSearch"]]):
    filters: list[FieldName] = Field(default_factory=list, max_length=8)


# The answer error formatter reads the literal directly from the unspecialized model.
TableNode.model_fields["component"].annotation = Literal["DataTable"]


class ResultNode(_StrictModel):
    component: Literal["Evidence", "Portrait", "Drilldown", "Filters", "Pagination"]
    run: RunRef
    metric: MetricKey | None = None


AnswerNode = Annotated[
    LayoutNode | TextNode | MetricNode | ChartNode | TableNode | SearchNode | ResultNode,
    Field(discriminator="component"),
]
LayoutNode.model_rebuild()


class UIBlock(_StrictModel):
    type: Literal["UI"]
    node: AnswerNode


class AgentAnswer(_StrictModel):
    kind: Literal["answer", "clarification", "unsupported"] = "answer"
    blocks: list[Annotated[TextBlock | FactBlock | UIBlock, Field(discriminator="type")]] = Field(
        default_factory=list, max_length=64
    )
    surfaces: list[AnswerNode] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def _content(self) -> AgentAnswer:
        if not self.blocks and not self.surfaces:
            raise ValueError("answer must contain blocks or surfaces")
        if self.kind != "answer" and not any(block.type == "Text" for block in self.blocks):
            raise ValueError("clarification and unsupported require a Text block")
        pending = [(block.node, 1) for block in self.blocks if isinstance(block, UIBlock)]
        pending.extend((node, 1) for node in self.surfaces)
        if len(pending) > 8:
            raise ValueError("answer exceeds 8 UI roots")
        size = sum(len(block.text) for block in self.blocks if isinstance(block, TextBlock))
        count = 0
        while pending:
            node, depth = pending.pop()
            count += 1
            if depth > 8 or count > 64:
                raise ValueError("surface depth exceeds 8 or node count exceeds 64")
            if isinstance(node, LayoutNode):
                pending.extend((child, depth + 1) for child in node.children)
            if isinstance(node, (LayoutNode, TextNode)):
                size += len(node.text or "")
        if size > 12000:
            raise ValueError("answer text exceeds 12000 characters")
        return self


class MetricClick(_StrictModel):
    metric: MetricKey


class GroupClick(_StrictModel):
    group_key: dict[str, str | None] = Field(min_length=1, max_length=12)
    measure: Literal["record_count", "student_count"]


class RemoveFilter(_StrictModel):
    remove_filter: FieldName


class ClearTimeRange(_StrictModel):
    clear_time_range: Literal[True]


class PageChange(_StrictModel):
    page: int = Field(ge=1, le=500)


SurfaceAction = MetricClick | GroupClick | RemoveFilter | ClearTimeRange | PageChange


class SurfaceUpdate(_StrictModel):
    target: Literal["main", "detail"]
    messages: list[dict[str, Any]]
    answer: AgentAnswer
    result: ResultEnvelope


class ToolStep(_StrictModel):
    tool: FieldName
    status: Literal["running", "completed", "retry", "clarification", "failed"]


class TurnTimelineItem(_StrictModel):
    messages: list[dict[str, Any]] = Field(default_factory=list, exclude_if=lambda messages: not messages)
    steps: list[ToolStep] = Field(default_factory=list, exclude_if=lambda steps: not steps)
    id: str
    turn_index: int = Field(ge=1)
    input_mode: Literal["natural_language", "drilldown_patch", "structured_spec"]
    user_message: str
    resolved_query: QuerySpec | None = None
    status: Literal["succeeded", "clarification_needed", "unsupported_domain", "failed"]
    run_id: str | None = None
    access_revoked: bool = False
    run_ids: list[str] = Field(default_factory=lambda data: (
        [data["run_id"]] if data["run_id"] and not data["access_revoked"] else []
    ))
    clarification: ClarificationPrompt | None = None
    error_code: str | None = None
    assistant_message: str | None = None
    answer: AgentAnswer | None = None
    answer_error: str | None = None
    created_at: str


class ConversationDetail(_StrictModel):
    conversation: ConversationSummary
    active_query: QuerySpec | None = None
    turns: list[TurnTimelineItem] = Field(default_factory=list)
    earlier_results: dict[str, list[ResultEnvelope]] = Field(default_factory=dict)
    latest_result: ResultEnvelope | None = None
    latest_results: list[ResultEnvelope] = Field(default_factory=lambda data: (
        [data["latest_result"]] if data["latest_result"] and data["latest_result"].query_run_id else []
    ))



class TurnResponse(_StrictModel):
    conversation_id: str
    conversation_lock_version: int = Field(ge=0)
    turn: TurnTimelineItem
    result: ResultEnvelope
    results: list[ResultEnvelope] = Field(default_factory=lambda data: (
        [data["result"]] if data["result"].query_run_id else []
    ))


def export_schemas() -> dict[str, Any]:
    return {
        "schema_version": CONTRACT_SCHEMA_VERSION,
        "query_spec_schema": QuerySpecAdapter.json_schema(by_alias=True),
        "result_envelope_schema": ResultEnvelope.model_json_schema(by_alias=True),
        "turn_request_schema": TurnRequest.model_json_schema(by_alias=True),
        "turn_response_schema": TurnResponse.model_json_schema(by_alias=True),
        "conversation_detail_schema": ConversationDetail.model_json_schema(by_alias=True),
        "agent_answer_schema": AgentAnswer.model_json_schema(by_alias=True),
        "metric_catalog": {k: v.model_dump(mode="json") for k, v in METRIC_CATALOG.items()},
    }


class ResourceNotFoundError(TeacherAgentError):
    status_code = 404
    code = "NOT_FOUND"


class ForbiddenRoleError(TeacherAgentError):
    status_code = 403
    code = "FORBIDDEN_ROLE"


class ConcurrencyConflictError(TeacherAgentError):
    status_code = 409
    code = "CONVERSATION_CHANGED"


class IdempotencyConflictError(TeacherAgentError):
    status_code = 409
    code = "IDEMPOTENCY_CONFLICT"


class RetryableToolInputError(TeacherAgentError):
    code = "RETRYABLE_TOOL_INPUT"


@dataclass(frozen=True, slots=True)
class TurnBudget:
    max_queries: int = 8
    max_tool_retries: int = 2
    max_turn_retries: int = 1

    @classmethod
    def from_env(cls) -> "TurnBudget":
        defaults = cls()
        try:
            budget = cls(
                max_queries=int(os.getenv("TEACHER_AGENT_MAX_QUERIES", str(defaults.max_queries))),
                max_tool_retries=int(os.getenv("TEACHER_AGENT_MAX_TOOL_RETRIES", str(defaults.max_tool_retries))),
                max_turn_retries=int(os.getenv("TEACHER_AGENT_MAX_TURN_RETRIES", str(defaults.max_turn_retries))),
            )
            if budget.max_queries < 1 or min(budget.max_tool_retries, budget.max_turn_retries) < 0:
                raise ValueError
        except ValueError:
            raise PlannerConfigError("教师查询次数或重试次数配置无效") from None
        return budget
