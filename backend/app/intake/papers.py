"""Student-scoped paper intake, continuation and quoted external suggestions."""

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import asdict
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db import AttachmentAnalysis, File, Submission
from ..materials.parsing import AttachmentText
from ..mcp.contracts import STUDENT, Arguments, Context, Tool, tool
from .contracts import Material, Outcome
from .paper_evidence import (
    Evidence,
    Source,
    external_value,
    extract,
    front_blocks,
    string,
)
from .paper_form import detect_edits, merge, required, statements
from .paper_store import (
    STRING_LIST,
    Memory,
    PaperIntakePending,
    bind_files,
    draft_of,
    effective_form,
    identities,
    lock_student,
    matches,
    memory,
    object_dict,
    own_submission,
    persist,
    reviewers,
    sources_identities,
    verified_bytes,
)

_EDITABLE = frozenset({"draft", "returned"})


class _Intake(BaseModel):
    sources: list[Source]
    answers: list[Evidence] = Field(default_factory=list)
    target: str | None = None
    reviewer_id: str | None = None


def _groups(materials: list[Material], student: str) -> list[list[Source]]:
    # Join transitively: one article page can connect a title-only byline to
    # an acceptance letter bearing just the DOI.
    groups: list[tuple[set[str], list[Source]]] = []
    for material in sorted(materials, key=lambda item: (item.sha256, item.file_id)):
        source = extract(material, student)
        group = [source]
        keys = sources_identities(group) | {"sha256:" + source.sha256}
        separate: list[tuple[set[str], list[Source]]] = []
        for aliases, previous in groups:
            if aliases & keys:
                keys.update(aliases)
                group.extend(previous)
            else:
                separate.append((aliases, previous))
        groups = [*separate, (keys, group)]
    return [group for _, group in groups]


def _coalesce(ctx: Context, groups: list[list[Source]]) -> Iterable[list[Source]]:
    if len(groups) <= 1:
        return groups
    # Two separate supplements can match different aliases of the same draft.
    # Present a single current version to the caller after applying both.
    by_work: dict[str, list[Source]] = {}
    for group in groups:
        candidates = matches(ctx, group, sources_identities(group))
        key = candidates[0].id if len(candidates) == 1 else _key(group)
        by_work.setdefault(key, []).extend(group)
    return by_work.values()


def _key(sources: Sequence[Source]) -> str:
    digest = hashlib.sha256("|".join(sorted({s.sha256 for s in sources})).encode())
    return "paper:" + digest.hexdigest()[:32]


def _reviewer(
    options: list[str], requested: str | None, sub: Submission | None
) -> str | None:
    if requested:
        if requested not in options:
            raise HTTPException(422, "请选择有效指导范围内的复核教师")
        return requested
    if sub and sub.reviewer_id in options:
        return sub.reviewer_id
    return options[0] if len(options) == 1 else None


def _result(
    key: str,
    sub: Submission | None,
    saved: Memory,
    reviewer: str | None,
    *,
    preview: bool = False,
    changed: bool = True,
) -> Outcome:
    missing = required(saved.form, saved.file_ids, reviewer)
    conflicts = saved.conflicts
    data: dict[str, object] = {
        "submission_id": sub.id if sub else None,
        "lock_version": saved.lock_version,
        "form": saved.form,
        "missing": missing,
        "conflicts": conflicts,
        "file_ids": saved.file_ids,
        "reviewer_id": reviewer,
        "evidence": [
            item.model_dump(mode="json", exclude_none=True) for item in saved.evidence
        ],
        "preview": preview,
    }
    if preview:
        return Outcome(key, "done", "已预览论文材料。", data)
    if conflicts:
        return Outcome(
            key,
            "needs_input",
            "请核对与原稿或其他证明有差异的字段：" + "、".join(conflicts),
            data,
        )
    if missing:
        question = (
            "你的具体贡献是什么？"
            if missing == ["contribution"]
            else "请补充：" + "、".join(missing)
        )
        return Outcome(key, "needs_input", "已保存论文工作稿。" + question, data)
    data["next_action"] = "submit_for_review"
    if not changed:
        return Outcome(key, "skipped", "该论文工作稿已包含这些材料。", data)
    return Outcome(key, "done", "论文工作稿资料齐全，可确认提交。", data)


def _pending(
    ctx: Context,
    intake: _Intake,
    key: str,
    candidates: list[Submission],
    reason: str,
    missing: str,
    *,
    preview: bool,
    pending: PaperIntakePending | None,
) -> Outcome:
    sub = candidates[0] if len(candidates) == 1 else None
    evidence = [item for source in intake.sources for item in source.evidence]
    saved = Memory(form=effective_form(ctx, sub) if sub else {})
    merge(ctx.user, saved.form, saved, [*evidence, *intake.answers])
    data: dict[str, object] = {
        "submission_id": sub.id if sub else None,
        "lock_version": sub.lock_version if sub else 0,
        "form": effective_form(ctx, sub) if sub else saved.form,
        "missing": [missing],
        "conflicts": saved.conflicts,
        "source_file_ids": [source.file_id for source in intake.sources],
        "evidence": [item.model_dump(exclude_none=True) for item in saved.evidence],
        "candidate_ids": [row.id for row in candidates],
        "preview": preview,
    }
    if missing == "reviewer_id":
        data["reviewer_ids"] = reviewers(ctx)
    if sub and sub.status == "archived":
        data["next_action"] = "open_progress_update"
    if not preview:
        if pending is None:
            pending = PaperIntakePending(id=str(uuid4()), student_id=ctx.user.id)
            ctx.session.add(pending)
        pending.data = intake.model_dump(mode="json")
        ctx.session.flush()
        data["pending_id"] = pending.id
    return Outcome(key, "needs_input", reason, data)


def _attached_evidence(
    ctx: Context,
    sub: Submission,
    saved: Memory,
    sources: list[Source],
    roles: dict[str, object],
) -> list[Evidence]:
    bound = bind_files(ctx, sub, sources, set(saved.removed_file_ids))
    incoming: list[Evidence] = []
    known_files = set(saved.uploads.values())
    for source in sources:
        row = bound.get(source.file_id)
        if not row:
            continue
        saved.uploads[source.file_id] = row.id
        if row.id not in saved.file_ids:
            saved.file_ids.append(row.id)
            roles[row.id] = source.role
        if row.id not in known_files:
            incoming.extend(
                item.model_copy(update={"attachment_id": row.id})
                for item in source.evidence
            )
            known_files.add(row.id)
    return incoming


def _apply(
    ctx: Context,
    sub: Submission | None,
    key: str,
    reviewer: str | None,
    sources: list[Source],
    additions: list[Evidence],
    *,
    preview: bool = False,
) -> Outcome:
    saved = memory(ctx, sub) if sub else Memory()
    draft = draft_of(sub) if sub else {}
    form = object_dict(draft.get("form"))
    file_ids = STRING_LIST.validate_python(draft.get("file_ids", []))
    roles = object_dict(draft.get("file_roles"))
    detect_edits(saved, form, file_ids)
    saved.file_ids = file_ids
    if preview:
        saved.file_ids.extend(source.file_id for source in sources)
        saved.lock_version = sub.lock_version if sub else 0
        merge(
            ctx.user,
            form,
            saved,
            [item for source in sources for item in source.evidence],
        )
        saved.form = form
        return _result(key, sub, saved, reviewer, preview=True)
    if sub is None:
        if not reviewer:
            raise HTTPException(422, "请选择有效复核教师")
        sub = Submission(
            id=str(uuid4()),
            student_id=ctx.user.id,
            kind="paper",
            reviewer_id=reviewer,
            draft={},
        )
        ctx.session.add(sub)
        ctx.session.flush()
    incoming = _attached_evidence(ctx, sub, saved, sources, roles)
    merge(ctx.user, form, saved, [*incoming, *additions])
    if additions:
        _check_added_identifiers(ctx, sub, form)
    saved.form = form
    draft.update(form=form, file_ids=saved.file_ids, file_roles=roles)
    draft.setdefault("reference_ids", [])
    changed = persist(ctx, sub, draft, reviewer or sub.reviewer_id, saved)
    return _result(key, sub, saved, reviewer, changed=changed)


def _check_added_identifiers(
    ctx: Context, sub: Submission, form: dict[str, object]
) -> None:
    keys = identities(form)
    if sum(key.startswith("doi:") for key in keys) > 1:
        raise HTTPException(409, "DOI 与文章链接指向不同作品，请核对原件")
    new_keys = keys - identities(effective_form(ctx, sub))
    if new_keys and any(row.id != sub.id for row in matches(ctx, [], new_keys)):
        raise HTTPException(409, "该作品已有关联申报，请核对目标工作稿")


def _match(
    ctx: Context,
    intake: _Intake,
    key: str,
    preview: bool,
    pending: PaperIntakePending | None = None,
) -> Outcome:
    keys = sources_identities(intake.sources)
    for item in intake.answers:
        keys.update(identities({item.field: item.value}))
    candidates = matches(ctx, intake.sources, keys)
    if intake.target:
        chosen = own_submission(ctx, intake.target)
        if candidates and chosen.id not in {sub.id for sub in candidates}:
            raise HTTPException(422, "目标工作稿与论文材料不匹配")
        candidates = [chosen]
    sub = candidates[0] if len(candidates) == 1 else None
    options = reviewers(ctx)
    reviewer = _reviewer(options, intake.reviewer_id, sub)
    if sub:
        keys.update(identities(effective_form(ctx, sub)))
    dois = {alias for alias in keys if alias.startswith("doi:")}
    titles = {alias for alias in keys if alias.startswith("title:")}
    if len(candidates) > 1 or len(dois) > 1 or (len(titles) > 1 and not intake.target):
        return _pending(
            ctx,
            intake,
            key,
            candidates,
            "论文标识有冲突，请核对材料和目标申报。",
            "submission_id",
            preview=preview,
            pending=pending,
        )
    if sub and sub.status not in _EDITABLE:
        existing = set(
            ctx.session.scalars(
                select(File.sha256).where(
                    File.submission_id == sub.id,
                    File.owner_id == ctx.user.id,
                )
            )
        )
        if all(source.sha256 in existing for source in intake.sources):
            return Outcome(
                key,
                "skipped",
                "已处理过相同的论文材料。",
                {
                    "submission_id": sub.id,
                    "lock_version": sub.lock_version,
                    "form": effective_form(ctx, sub),
                    "missing": [],
                },
            )
        archived = sub.status == "archived"
        intake.target = sub.id
        return _pending(
            ctx,
            intake,
            key,
            candidates,
            "已归档，请确认开启进展更新后继续。"
            if archived
            else "请等待当前审核决定后继续。",
            "open_progress_update" if archived else "review_decision",
            preview=preview,
            pending=pending,
        )
    if not sub and not titles:
        return _pending(
            ctx,
            intake,
            key,
            candidates,
            "请补充论文题名或指定已有申报的 submission_id。",
            "title",
            preview=preview,
            pending=pending,
        )
    if not reviewer and not sub:
        return _pending(
            ctx,
            intake,
            key,
            candidates,
            "请选择有效的复核教师。",
            "reviewer_id",
            preview=preview,
            pending=pending,
        )
    return _apply(
        ctx, sub, key, reviewer, intake.sources, intake.answers, preview=preview
    )


def process(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
    if ctx.user.role != "student" or not ctx.user.enabled:
        raise HTTPException(403, "仅学生可办理本人论文")
    groups = _groups(materials, ctx.user.name)
    if not preview:
        lock_student(ctx)
    return [
        _match(ctx, _Intake(sources=group), _key(group), preview)
        for group in _coalesce(ctx, groups)
    ]


def _current(ctx: Context, submission_id: str, version: object) -> Submission:
    sub = own_submission(ctx, submission_id)
    if (
        sub.status not in _EDITABLE
        or type(version) is not int
        or sub.lock_version != version
    ):
        raise HTTPException(409, "论文工作稿状态或版本已变化，请刷新后重试")
    return sub


def resolve(ctx: Context, old: Outcome, answer: dict[str, object]) -> Outcome:
    lock_student(ctx)
    if old.data.get("preview") or old.status != "needs_input" or not answer:
        raise HTTPException(422, "请为待补论文提供补充内容")
    additions = statements(ctx.user, answer)
    target = string(answer.get("submission_id"))
    requested = string(answer.get("reviewer_id"))
    if pending_id := string(old.data.get("pending_id")):
        pending = ctx.session.get(PaperIntakePending, pending_id)
        if not pending or pending.student_id != ctx.user.id:
            raise HTTPException(404, "待补材料不存在")
        intake = _Intake.model_validate(pending.data)
        intake.answers.extend(additions)
        intake.target = target or intake.target
        intake.reviewer_id = requested or intake.reviewer_id
        result = _match(ctx, intake, old.key, False, pending)
        if "pending_id" not in result.data:
            ctx.session.delete(pending)
        return result
    sub = _current(
        ctx, string(old.data.get("submission_id")), old.data.get("lock_version")
    )
    if target and target != sub.id:
        raise HTTPException(422, "请在原论文申报中补充信息")
    reviewer = _reviewer(reviewers(ctx), requested, sub)
    return _apply(ctx, sub, old.key, reviewer, [], additions)


class ProposedField(Arguments):
    field: Literal[
        "title",
        "journal",
        "authors",
        "doi",
        "article_url",
        "contribution",
        "submission_date",
        "acceptance_date",
        "publication_date",
        "publication_status",
    ]
    value: str = Field(min_length=1, max_length=2000)
    file_id: str = Field(min_length=1, max_length=100)
    page_number: int | None = Field(default=None, ge=1)
    paragraph_id: str | None = Field(default=None, min_length=1, max_length=128)
    quote: str = Field(min_length=1, max_length=4000)


class Proposals(Arguments):
    submission_id: str = Field(min_length=1, max_length=36)
    expected_lock_version: int = Field(ge=0)
    changes: list[ProposedField] = Field(min_length=1, max_length=32)


def _verified_proposal(
    ctx: Context, sub: Submission, saved: Memory, proposal: ProposedField
) -> Evidence:
    file_id = saved.uploads.get(proposal.file_id, proposal.file_id)
    file = ctx.session.get(File, file_id)
    if (
        not file
        or file.status != "ready"
        or file.submission_id != sub.id
        or file.owner_id != ctx.user.id
        or file.id not in saved.file_ids
    ):
        raise HTTPException(404, "工作稿中没有可用的引用附件")
    if proposal.page_number is None and proposal.paragraph_id is None:
        raise HTTPException(422, "请指定引用页码或段落")
    analysis = ctx.session.get(AttachmentAnalysis, file.id)
    if not analysis or analysis.status != "ready":
        raise HTTPException(409, "附件解析尚不可用")
    verified_bytes(ctx.root, file.storage_key, file.sha256)
    for block in front_blocks(
        AttachmentText.model_validate(raw) for raw in analysis.blocks
    ):
        if (
            block.file_id != file.id
            or (block.sha256 and block.sha256 != file.sha256)
            or block.page_number != proposal.page_number
            or block.paragraph_id != proposal.paragraph_id
        ):
            continue
        value = external_value(
            proposal.field, proposal.value, proposal.quote, ctx.user.name, block
        )
        if value is not None:
            return Evidence(
                field=proposal.field,
                value=value,
                method="external_agent",
                quote=proposal.quote,
                file_id=proposal.file_id,
                attachment_id=file.id,
                page_number=block.page_number,
                paragraph_id=block.paragraph_id,
            )
    raise HTTPException(422, "无法根据指定原件位置及引用原文核实建议值")


def propose_changes(ctx: Context, inputs: Proposals) -> dict[str, object]:
    lock_student(ctx)
    sub = _current(ctx, inputs.submission_id, inputs.expected_lock_version)
    saved = memory(ctx, sub)
    saved.file_ids = STRING_LIST.validate_python(draft_of(sub).get("file_ids", []))
    additions = [
        _verified_proposal(ctx, sub, saved, change) for change in inputs.changes
    ]
    reviewer = _reviewer(reviewers(ctx), None, sub)
    result = _apply(ctx, sub, "paper:" + sub.id, reviewer, [], additions)
    return asdict(result)


TOOLS: tuple[Tool, ...] = (
    tool(
        "propose_changes",
        "为本人论文工作稿补充可核验的字段建议。每项传 field、value、file_id、page_number 或 paragraph_id、原文 quote。"
        "请使用当前 expected_lock_version，冲突留待本人核对。",
        STUDENT,
        Proposals,
        propose_changes,
        write=True,
    ),
)
