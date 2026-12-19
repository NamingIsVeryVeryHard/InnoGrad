"""Flat, independently callable queries for the teacher MCP endpoint."""
from dataclasses import dataclass
from typing import Annotated, Generic, Literal, Protocol, TypedDict, TypeVar, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.json_schema import JsonSchemaValue
from sqlalchemy.orm import Session

from ..db import Audit, User, uid
from .achievements import ACHIEVEMENT_TOOLS
from .contract import (
    BreakdownRow, MetricCard, ResultEnvelope, GradeFilter, ISO_DATE_PATTERN, MCP_QUERY_TOOL, PAPER_STATUS_DATE_FIELD, PaperFilterWith, PaperGroupDimension, PaperQueryOptions,
    PaperQuerySpec, PaperSortKey, QuerySpec, PaperTimeRange, PublicationStatus, StudentDegree,
    SUBJECT_FIELDS, StudentSelection, TeacherAgentError, VisibleReviewStatus,
)
from .privacy import agent_tool_view, resolve_subjects, student_ids
from .queries import _roster, roster, student_clarification
from .query_runs import query_scope, record_run
from .scholarships import SCHOLARSHIP_TOOLS


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


def _predicates(**fields):
    return [{"field": field, "value": value} for field, value in fields.items() if value is not None]


class _AgentPaperSort(_Input):
    field: Literal[PaperSortKey, "grade"] = "status_date"
    direction: Literal["asc", "desc"] = "desc"


class _AgentPaperSpec(PaperQueryOptions):
    filters: list[PaperFilterWith[GradeFilter]] = Field(default_factory=list, max_length=16)
    group_by: list[Literal[PaperGroupDimension, "grade", "stage"]] = Field(default_factory=list, max_length=2)
    sort: _AgentPaperSort = Field(default_factory=_AgentPaperSort)

    def query(self) -> PaperQuerySpec:
        data = self.model_dump()
        if self.operation == "list" and "metrics" not in self.include:
            data["include"].append("metrics")
        for item in data["filters"]:
            if item["field"] == "grade":
                item["field"] = "year"
        data["group_by"] = ["year" if field == "grade" else field for field in self.group_by]
        if self.sort.field == "grade":
            data["sort"]["field"] = "year"
        return PaperQuerySpec.model_validate(data)


_Spec = TypeVar("_Spec", _AgentPaperSpec, PaperQuerySpec)


class _PaperInput(_Input, Generic[_Spec]):
    spec: _Spec
    all_students: bool = Field(default=False, description="已点名学生时，明确查询整个授权范围作对比。")

    @model_validator(mode="after")
    def validate_scope(self):
        if self.all_students and any(item.field in SUBJECT_FIELDS for item in self.spec.filters):
            raise ValueError("全体对比不能同时筛选指定学生")
        return self

    def format_payload(self, result: ResultEnvelope, base_url: str) -> dict[str, object]:
        del base_url
        return result.model_dump(mode="json", by_alias=True, exclude_none=True)


class PaperInput(_PaperInput[_AgentPaperSpec]):
    def to_spec(self) -> PaperQuerySpec:
        return self.spec.query()


class _PublicPaperInput(_PaperInput[PaperQuerySpec]):
    model_config = ConfigDict(title="PaperInput")

    def to_spec(self) -> PaperQuerySpec:
        return self.spec


class _PaperFilters(StudentSelection, _Input):
    year: int | None = Field(default=None, ge=1, le=9999, description="整年只传 year，如 2026。按论文当前状态对应的投稿、录用或发表日期筛选。")
    date_from: Annotated[str, Field(pattern=ISO_DATE_PATTERN)] | None = Field(
        default=None, description="起始日期（含），与 date_to 同传，与 year 互斥。")
    date_to: Annotated[str, Field(pattern=ISO_DATE_PATTERN)] | None = Field(
        default=None, description="结束日期（含），格式 YYYY-MM-DD。")
    publication_status: PublicationStatus | None = Field(default=None, description="投稿 submitted、录用 accepted、发表 published。")
    review_status: VisibleReviewStatus | None = Field(
        default=None, description="默认查询当前有效归档。指定未归档的审核状态时查询最新提交版本。")
    degree: StudentDegree | None = None
    grade: str | None = Field(default=None, min_length=1, max_length=30, description="学生入学年级，如 2023级。")
    major: str | None = Field(default=None, min_length=1, max_length=100)
    keyword: str | None = Field(default=None, min_length=1, max_length=200, description="论文标题包含的关键词。")

    @model_validator(mode="after")
    def validate_dates(self):
        if (self.date_from is None) != (self.date_to is None):
            raise ValueError("请同时提供 date_from 和 date_to。")
        if self.year is not None and self.date_from is not None:
            raise ValueError("year 与日期范围只能选择一种。")
        return self

    def query_fields(self):
        start, end = self.date_from, self.date_to
        if self.year is not None:
            start, end = f"{self.year:04}-01-01", f"{self.year:04}-12-31"
        time_range = None
        if start is not None:
            field = PAPER_STATUS_DATE_FIELD[self.publication_status] if self.publication_status is not None else "status_date"
            time_range = PaperTimeRange(date_from=start, date_to=end, field=field)
        return {
            "time_range": time_range,
            "filters": _predicates(publication_status=self.publication_status, review_status=self.review_status,
                                   degree=self.degree, major=self.major, year=self.grade, title=self.keyword, **self.selection()),
            "basis": "current_effective_archives" if self.review_status in (None, "archived") else "submitted_latest",
        }


class _SummaryInput(_PaperFilters):
    group_by: Literal[PaperGroupDimension, "grade"] | None = Field(
        default=None, description="按月趋势用 month，须提供 year 或日期范围。每个分组返回可直接执行的 list_papers 下钻参数。")

    def to_spec(self) -> PaperQuerySpec:
        group = "year" if self.group_by == "grade" else self.group_by
        return PaperQuerySpec.model_validate({
            **self.query_fields(), "operation": "aggregate", "group_by": [group] if group else [], "include": ["metrics"],
        })

    def format_payload(self, result: ResultEnvelope, base_url: str) -> dict[str, object]:
        del base_url
        summary = result.summary
        assert summary is not None
        filters = self.model_dump(by_alias=True, exclude={"group_by"}, exclude_defaults=True)
        return _base_payload(result) | {
            "metrics": [_summary_row(card, filters) for card in summary.metrics],
            "breakdown": [_summary_row(row, filters) for row in summary.breakdown],
        }


class _ListInput(_PaperFilters):
    subject: Literal["paper", "student", "roster", "unmatched_students"] = Field(
        default="paper", description="paper 论文，student 有匹配记录的学生，roster 完整指导名单含零记录，unmatched_students 没有匹配论文的学生。名单人数看 pagination.total。")
    page: int = Field(default=1, ge=1, le=500)
    page_size: int = Field(default=50, ge=1, le=100)

    def to_spec(self) -> PaperQuerySpec:
        return PaperQuerySpec(**self.query_fields(), operation="list", page=self.page, page_size=self.page_size,
                              distinct_subject="paper_record" if self.subject == "paper" else self.subject,
                              include=["metrics", "items", "sources"])


_AGENT_PAPER_CONFIG = ConfigDict(
    alias_generator=lambda field: "title_contains" if field == "keyword" else field,
    validate_by_name=False,
)


class _AgentSummaryInput(_SummaryInput):
    model_config = _AGENT_PAPER_CONFIG


class _AgentListInput(_ListInput):
    model_config = _AGENT_PAPER_CONFIG


class _RosterInput(StudentSelection, _Input):
    grade: str | None = Field(default=None, min_length=1, max_length=30)
    degree: StudentDegree | None = None
    major: str | None = Field(default=None, min_length=1, max_length=100)
    page: int = Field(default=1, ge=1, le=500)
    page_size: int = Field(default=50, ge=1, le=100)

    def to_spec(self) -> PaperQuerySpec:
        return _ListInput(subject="roster", **self.model_dump()).to_spec()


class _PortraitInput(_Input):
    student_id: str | None = Field(default=None, min_length=1, max_length=64, description="学生 ID，精确匹配。")
    student_name: str | None = Field(default=None, min_length=1, max_length=100, description="学生姓名，支持部分匹配。")
    student_number: str | None = Field(default=None, min_length=1, max_length=100, description="学号，精确匹配。")

    @model_validator(mode="after")
    def one_selector(self):
        if len(self.model_dump(exclude_none=True)) != 1:
            raise ValueError("请提供 student_id、student_name 或 student_number 中的一项。")
        return self

    def to_spec(self) -> PaperQuerySpec:
        return PaperQuerySpec(operation="portrait", filters=_predicates(**self.model_dump()), include=["metrics", "portrait", "items"])

    def format_payload(self, result: ResultEnvelope, base_url: str) -> dict[str, object]:
        assert result.portrait is not None
        portrait = result.portrait.model_dump(
            exclude={"portrait_url": True, "records": {"__all__": {"source_id", "field_pointers"}}}, exclude_none=True,
        )
        portrait["portrait_url"] = f"{base_url}/prototype/?student={portrait['student_id']}#portraits"
        portrait["grade"] = portrait.pop("year")
        for record in portrait["records"]:
            for file in record["files"]:
                file["download_url"] = base_url + file["download_url"]
        return _base_payload(result) | {
            "portrait": portrait,
            "summary": (f"{portrait['student_name']}的画像中有 {portrait['counts']['paper_records']} 条论文记录。"
                        f"[查看这位学生的成长画像]({portrait['portrait_url']})"),
        }


@runtime_checkable
class _SpecInput(Protocol):
    def to_spec(self) -> QuerySpec: ...


@runtime_checkable
class _PayloadFormatter(Protocol):
    def format_payload(self, result: ResultEnvelope, base_url: str) -> dict[str, object]: ...


@dataclass(frozen=True)
class _Tool:
    model: type[BaseModel]
    title: str
    description: str
    agent_model: type[BaseModel] | None = None
    agent_description: str | None = None

    def resolve(self, *, public: bool) -> tuple[type[BaseModel], str]:
        if public:
            return self.model, self.description
        return self.agent_model or self.model, self.agent_description or self.description


_TOOLS: dict[str, _Tool] = {
    MCP_QUERY_TOOL: _Tool(
        _PublicPaperInput,
        "查询论文",
        "论文高级查询，支持多维分组、指定日期字段和投影。自然年用 time_range，filters.year 仅表示学生入学年级。include 限定返回内容，省略可取得默认指标和明细。",
        agent_model=PaperInput,
        agent_description="论文高级查询，支持多维分组、指定日期字段和投影。自然年用 spec.time_range 的 from 和 to，grade 仅表示学生入学年级。include 省略可取得默认指标和明细，list 始终附带记录数和去重人数。",
    ),
    "summarize_papers": _Tool(
        _SummaryInput,
        "统计论文",
        "统计筛选后的论文申报记录数和去重学生数，可按一个维度分组。",
        agent_model=_AgentSummaryInput,
    ),
    "list_papers": _Tool(
        _ListInput,
        "核对论文明细",
        "分页列出论文申报记录或去重学生。查看指定分组时使用该组的 drilldown.arguments。"
        "items 中的 student_id 可查画像，files 中的 download_url 指向原件。",
        agent_model=_AgentListInput,
    ),
    "list_students": _Tool(
        _RosterInput,
        "查询指导名单",
        "列出当前可见的学生，含没有成果的学生。名单总人数取 pagination.total。附带各学生的有效归档论文记录数。",
    ),
    "get_student_portrait": _Tool(
        _PortraitInput,
        "查询学生画像",
        "按姓名、学号或学生 ID 查询成长画像。匹配多人时请教师从候选人中选择。",
    ),
    **{
        name: _Tool(category.model, category.title, category.description)
        for name, category in ACHIEVEMENT_TOOLS.items()
    },
    **{
        name: _Tool(model, title, description)
        for name, (model, title, description) in SCHOLARSHIP_TOOLS.items()
    },
}
TOOL_NAMES = frozenset(_TOOLS)
TOOL_TITLES = {name: tool.title for name, tool in _TOOLS.items()}


class ToolDescription(TypedDict):
    name: str
    title: str
    description: str
    inputSchema: JsonSchemaValue


def _catalog(*, public: bool) -> list[ToolDescription]:
    entries: list[ToolDescription] = []
    for name, tool in _TOOLS.items():
        model, description = tool.resolve(public=public)
        entries.append({"name": name, "title": tool.title, "description": description, "inputSchema": model.model_json_schema()})
    return entries


TOOLS = _catalog(public=False)
PUBLIC_TOOLS = _catalog(public=True)


def parse_tool(name: str, arguments: dict[str, object], *, public: bool = False) -> tuple[BaseModel, QuerySpec]:
    model, _ = _TOOLS[name].resolve(public=public)
    params = model.model_validate(arguments)
    assert isinstance(params, _SpecInput)
    return params, params.to_spec()


def _summary_row(row: BreakdownRow | MetricCard, filters: dict[str, object]) -> dict[str, object]:
    data = row.model_dump(exclude={"drilldown_patch"}, exclude_none=True)
    if data.get("subject") == "paper_record":
        data["subject"] = "paper"
    if "year" in data.get("group_key", {}):
        data["group_key"]["grade"] = data["group_key"].pop("year")
    patch = row.drilldown_patch
    if patch is not None:
        arguments: dict[str, object] = {**filters, "subject": "student" if patch.distinct_subject == "student" else "paper"}
        if patch.time_range:
            arguments.pop("year", None)
            arguments.update(date_from=patch.time_range.date_from, date_to=patch.time_range.date_to)
        for predicate in patch.set_filters:
            arguments["grade" if predicate.field == "year" else predicate.field] = predicate.value
        data["drilldown"] = {"tool": "list_papers", "arguments": arguments}
    return data


def _base_payload(result: ResultEnvelope) -> dict[str, object]:
    summary = result.summary
    assert summary is not None
    return {"status": result.status, "summary": summary.headline, "data_as_of": summary.data_as_of, "basis": summary.basis}


def _list_payload(result: ResultEnvelope, base_url: str) -> dict[str, object]:
    assert result.pagination is not None
    sources = {source.source_id: source for source in result.sources}
    items: list[dict[str, object]] = []
    for item in result.items:
        row = item.model_dump(exclude={"source_ids", "links", "year"}, exclude_none=True)
        if item.item_kind == "achievement_record":
            row.update(row.pop("fields"))
        if item.item_kind in ("achievement_record", "paper_record") and len(item.source_ids) > 1:
            row["related_submissions"] = [
                sources[source_id].model_dump(include={"submission_id", "version_id", "archive_id"})
                for source_id in item.source_ids[1:]
            ]
        row["grade"] = item.year
        row["files"] = [file.model_dump() | {"download_url": base_url + file.download_url}
                        for source_id in item.source_ids for file in sources[source_id].files]
        items.append(row)
    return _base_payload(result) | {"items": items, "pagination": result.pagination.model_dump()}


def _payload(result: ResultEnvelope, params: BaseModel, base_url: str) -> dict[str, object]:
    if isinstance(params, _PayloadFormatter):
        return params.format_payload(result, base_url)
    return _list_payload(result, base_url)


class _ToolRows(TypedDict, total=False):
    metrics: list[dict[str, object]]
    breakdown: list[dict[str, object]]
    items: list[dict[str, object]]


def turn_tool_view(result, params):
    view = agent_tool_view(result)
    if isinstance(params, (PaperInput, _PortraitInput)):
        return view
    payload = cast(_ToolRows, _payload(result, params, ""))
    if "metrics" in payload:
        view["breakdown"] = [
            detail | row for row, detail in zip(view["breakdown"], payload.get("breakdown", []), strict=True)
        ]
        view["drilldowns"] = {row["key"]: row["drilldown"] for row in payload["metrics"] if "drilldown" in row}
    for row, detail in zip(view["items"], payload.get("items", []), strict=True):
        if row["item_kind"] == "achievement_record":
            for key, value in row.pop("fields").items():
                row.setdefault(key, value)
        if "files" in detail:
            row["files"] = detail["files"]
        extras = cast(list[dict[str, object]], detail.get("applications", []))
        for application, extra in zip(row.get("applications", []), extras, strict=True):
            application["files"] = extra["files"]
    return view


def call_tool(session: Session, user: User, name: str, arguments: dict[str, object], base_url: str) -> dict[str, object]:
    """The caller owns the transaction and catches input/domain errors inside it."""
    request_id = uid()
    try:
        params, original = parse_tool(name, arguments, public=True)
        scope = query_scope(session, user)
        spec = original
        if any(item.field in SUBJECT_FIELDS for item in original.filters):
            spec = cast(QuerySpec, resolve_subjects(original, roster(session, scope[0])))
        selected = cast(list[str], student_ids(spec))
        if len(selected) > 1 and any(f.field in ("student_number", "student_name") for f in original.filters):
            clarification = student_clarification(session, selected)
        else:
            result = record_run(session, user, spec, scope, run_id=request_id)
            clarification = result.clarification
    except (ValidationError, TeacherAgentError):
        session.add(Audit(actor_id=user.id, action="teacher_agent.query.error", object_id=request_id))
        raise
    if clarification:
        session.add(Audit(actor_id=user.id, action="teacher_agent.query.clarification", object_id=request_id))
        matches = clarification.student_candidates
        students = _roster(session, [entry.student_id for entry in matches], [])
        candidates = [
            entry.model_dump(exclude={"year"}) | {"grade": entry.year, "student_number": students[entry.student_id]["student_number"]}
            for entry in matches if entry.student_id in students
        ]
        return {"status": "clarification_needed", "summary": clarification.message, "candidates": candidates}
    if result.applied_query.domain != "paper":
        session.add(Audit(actor_id=user.id, action=f"teacher_agent.{name}", object_id=request_id))
    return _payload(result, params, base_url)
