"""Prepare a reviewable import. Only apply_import may write to student records."""

from typing import Annotated

from fastapi import HTTPException
from pydantic import Field, ValidationError

from ..materials.parsing import AttachmentText
from ..mcp.contracts import STAFF, Arguments, Context
from . import portfolio_store
from .batches import IntakeFile, ItemStatus
from .contracts import Material, Outcome
from .paper_evidence import literal_quote
from .portfolio_extract import extract_documents
from .portfolio_extract_labels import IDENTITY, LABELS, clean_value
from .portfolio_extract_table import finish
from .portfolio_match import match
from .portfolio_types import Action, Citation, Kind, Proposal
from .students import Number

_MAX_ROWS = 5000
_LABELS: dict[Action, str] = {
    "create": "待新增",
    "update": "待补充",
    "duplicate": "重复材料",
    "review": "待核对",
    "skip": "已跳过",
    "applied": "已登记",
    "rolled_back": "已撤销",
}


class Resolution(Arguments):
    key: str = Field(min_length=1, max_length=300)
    student_numbers: list[Number] | None = Field(
        default=None, min_length=1, max_length=100
    )
    skip: bool = False
    kind: Kind | None = None
    fields: dict[
        Annotated[str, Field(pattern=r"^[a-z][a-z_]{0,48}$")],
        Annotated[str, Field(max_length=2000)],
    ] = Field(default_factory=dict, max_length=50)
    omit_fields: list[str] = Field(default_factory=list, max_length=50)


def outcome(item: Proposal) -> Outcome:
    status: ItemStatus = "done"
    if item.action == "review":
        status = "needs_input"
    if item.action in ("duplicate", "skip", "rolled_back"):
        status = "skipped"
    summary = f"{item.title} · {_LABELS[item.action]}"
    if item.reason:
        summary += f"。{item.reason}"
    return Outcome(
        item.key, status, summary, item.model_dump(mode="json", exclude_none=True)
    )


def plan(ctx: Context, items: list[Proposal]) -> list[Proposal]:
    seen: set[tuple[str, str]] = set()
    active: list[Proposal] = []
    # Reload order can change when timestamps tie. Keep the original correction
    # ahead of its duplicate, and never replace an already registered copy.
    priority = {"applied": 0, "duplicate": 2}
    for item in sorted(items, key=lambda row: priority.get(row.action, 1)):
        if item.action in ("skip", "rolled_back"):
            continue
        if item.action != "applied":
            item.profile_updates = {}
        identity = (item.sha256, item.key.rsplit(":", 1)[-1])
        if item.action == "applied":
            seen.add(identity)
        elif identity in seen:
            item.action = "duplicate"
            item.reason = "本批已有相同的原件"
            item.candidates = []
            item.students = []
        else:
            active.append(item)
            seen.add(identity)
    match(ctx, active)
    by_key = {item.key: item for item in portfolio_store.preview(ctx, active)}
    return [by_key.get(item.key, item) for item in items]


def prepare(ctx: Context, materials: list[Material]) -> list[Outcome]:
    if ctx.user.role not in STAFF:
        raise HTTPException(403, "仅教师可登记学生材料")
    items: list[Proposal] = []
    failures: list[Outcome] = []
    for material in materials:
        try:
            documents = extract_documents(material)
        except (ValidationError, ValueError, OverflowError):
            documents = []
        if not documents:
            failures.append(
                Outcome(
                    f"extract:{material.file_id}",
                    "failed",
                    f"{material.name} 未能提取材料，请核对原件",
                    {"file_id": material.file_id, "stage": "process"},
                )
            )
            continue
        if len(items) + len(documents) > _MAX_ROWS:
            raise HTTPException(422, f"单批材料超过 {_MAX_ROWS} 项，请分批上传")
        for index, doc in enumerate(documents):
            items.append(
                Proposal(
                    **doc.model_dump(),
                    key=f"material:{material.file_id}:{index}",
                    file_id=material.file_id,
                    sha256=material.sha256,
                )
            )
    return [outcome(item) for item in plan(ctx, items)] + failures


def _corrections(
    ctx: Context, item: Proposal, fields: dict[str, str]
) -> list[Citation]:
    source = ctx.session.get_one(IntakeFile, item.file_id)
    if source.sha256 != item.sha256:
        raise HTTPException(409, "材料与预览时不一致，请重新上传")
    blocks = [AttachmentText.model_validate(block) for block in source.blocks or []]
    rows = {ref.row for ref in item.evidence if ref.row is not None}
    paragraphs = {ref.paragraph_id for ref in item.evidence if ref.paragraph_id}
    if rows:
        blocks = [
            block
            for block in blocks
            if block.paragraph_id in paragraphs
            or any(
                block.paragraph_id in (f"row:{ref.row}", f"{ref.sheet}!{ref.row}")
                for ref in item.evidence
                if ref.row
            )
        ]
    corrected: list[Citation] = []
    for field, value in fields.items():
        block = next((b for b in blocks if literal_quote(value, b.text)), None)
        if block is None:
            raise HTTPException(422, f"字段 {field} 的值无法在这份材料的原文中定位")
        corrected.append(
            Citation(
                field=field,
                quote=value,
                page_number=block.page_number,
                paragraph_id=block.paragraph_id,
            )
        )
    return corrected


def correct(ctx: Context, item: Proposal, change: Resolution) -> None:
    if item.action in ("applied", "rolled_back"):
        raise HTTPException(409, "这项材料已登记或已撤销")
    if change.skip:
        item.action = "skip"
        item.profile_updates = {}
        item.reason = "经核对跳过"
        return
    if change.kind is not None and change.kind != item.kind:
        if "roster" in (item.kind, change.kind):
            raise HTTPException(422, "建档只能使用原始名单行")
        item.kind = change.kind
    if change.student_numbers:
        if len(set(change.student_numbers)) != len(change.student_numbers):
            raise HTTPException(422, "请去除重复学号")
        item.confirmed_numbers = change.student_numbers
    supplied = {name: value for name, value in change.fields.items() if value}
    omitted = set(change.omit_fields).union(change.fields.keys() - supplied.keys())
    if omitted.intersection(("student_number", "name", "authors")):
        raise HTTPException(422, "请保留原件中的学号、姓名和署名")
    if omitted.intersection(supplied):
        raise HTTPException(422, "同一字段不能同时补充和忽略")
    if item.kind == "roster" and change.fields.keys() & {"student_number", "name"}:
        raise HTTPException(422, "身份信息有误时请重新提供名单")
    allowed = LABELS[item.kind].keys() | IDENTITY.keys() | {"title"}
    if supplied.keys() - allowed:
        raise HTTPException(422, "请提供与材料类型相符的字段")
    citations = _corrections(ctx, item, supplied) if supplied else []
    for field in omitted:
        item.fields.pop(field, None)
    for field, raw in supplied.items():
        value, problem = clean_value(field, raw)
        if problem or not value:
            raise HTTPException(422, problem or f"核对字段 {field} 的内容")
        item.fields[field] = value
    item.evidence = [
        e
        for e in item.evidence
        if e.field not in omitted and e.field not in change.fields
    ] + citations
    if (
        change.kind
        or change.fields
        or omitted
        or (item.weak_identity and change.student_numbers)
    ):
        document = finish(item.kind, item.fields, item.evidence, [], item.weak_identity)
        item.title = document.title
        item.problem = document.problem
        if item.kind not in ("unknown", "roster") and not (
            item.fields.keys() - IDENTITY.keys()
        ):
            item.problem = "请补充这份材料中的有效字段"
    item.action = "review"
