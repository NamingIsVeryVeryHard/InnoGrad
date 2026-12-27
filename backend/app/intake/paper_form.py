"""Combine rule, external and student evidence into the submission form."""

from collections import defaultdict
from collections.abc import Iterable, Mapping

from fastapi import HTTPException

from ..db import User
from ..submissions.forms import AUTHOR_IDENTITIES, validate_submission_form
from .paper_evidence import (
    FIELDS,
    STATUS_DATE,
    STATUSES,
    Evidence,
    Value,
    clean,
    comparable,
    doi,
    link,
    names_from_form,
    normalized,
    string,
)
from .paper_store import Memory

_MANUAL_FIELDS = FIELDS - {"publication_status", *STATUS_DATE.values()}


def statements(user: User, answer: Mapping[str, object]) -> list[Evidence]:
    items: list[Evidence] = []
    for field, raw in answer.items():
        if field in {"reviewer_id", "submission_id"}:
            if not string(raw):
                raise HTTPException(422, f"请指定有效的 {field}")
            continue
        if field not in _MANUAL_FIELDS:
            raise HTTPException(
                422, f"不能通过本人陈述填写 {field}，论文状态与日期须提供原件证据"
            )
        if field == "author_order" and type(raw) is int:
            raw = str(raw)
        if field == "authors" and isinstance(raw, list):
            raw = "\n".join(names_from_form(answer))
        if not isinstance(raw, str) or (value := clean(field, raw)) is None:
            raise HTTPException(422, f"{field} 的补充内容无效")
        items.append(
            Evidence(
                method="student",
                actor_id=user.id,
                field=field,
                value=value,
                quote=raw,
            )
        )
    return items


def _field(form: Mapping[str, object], key: str) -> object:
    if key == "authors":
        return names_from_form(form)
    value = form.get(key)
    if key == "doi":
        return doi(value) or value
    if key == "author_order" and isinstance(value, str):
        return clean(key, value)
    return value


def detect_edits(
    saved: Memory, form: Mapping[str, object], file_ids: list[str]
) -> None:
    if not saved.form:
        return
    for key in FIELDS:
        if _field(form, key) != _field(saved.form, key):
            if key not in saved.protected:
                saved.protected.append(key)
            saved.conflicts.pop(key, None)
    removed = set(saved.removed_file_ids) | (set(saved.file_ids) - set(file_ids))
    saved.removed_file_ids = sorted(removed - set(file_ids))


def _write(form: dict[str, object], field: str, value: Value) -> None:
    if field == "authors" and isinstance(value, list):
        form["authors"] = [
            {"name": name, "order": index, "is_self": index == form.get("author_order")}
            for index, name in enumerate(value, 1)
        ]
    else:
        form[field] = value


def _choose(
    form: dict[str, object], saved: Memory, field: str, candidates: list[Evidence]
) -> None:
    current = _field(form, field)
    statement = next(
        (item for item in reversed(candidates) if item.method == "student"), None
    )
    if statement:
        if (
            current
            and comparable(current) != comparable(statement.value)
            and field not in saved.conflicts
        ):
            raise HTTPException(409, f"{field} 已有内容，请先核对工作稿")
        _write(form, field, statement.value)
        saved.conflicts.pop(field, None)
        if field not in saved.protected:
            saved.protected.append(field)
        return
    values: list[Value] = list(saved.conflicts.get(field, []))
    for item in candidates:
        if not any(comparable(value) == comparable(item.value) for value in values):
            values.append(item.value)
    if field == "publication_status":
        newest = max((str(value) for value in values), key=STATUSES.__getitem__)
        if STATUSES.get(string(current), -1) >= STATUSES[newest]:
            return
        if STATUS_DATE[newest] in saved.conflicts or not form.get(STATUS_DATE[newest]):
            saved.conflicts[field] = [newest]
            return
        if field not in saved.protected:
            form[field] = newest
            return
    if len(values) == 1 and comparable(current) == comparable(values[0]):
        return
    if current or field in saved.protected or len(values) > 1:
        saved.conflicts[field] = values
        return
    _write(form, field, values[0])


def _self_author(user: User, form: dict[str, object], saved: Memory) -> None:
    authors = names_from_form(form)
    if not authors or "authors" in saved.conflicts:
        return
    positions = [
        index
        for index, name in enumerate(authors, 1)
        if normalized(name) == normalized(user.name)
    ]
    order = _field(form, "author_order")
    source = next(
        (
            item
            for item in saved.evidence
            if item.field == "authors" and item.value == authors
        ),
        None,
    )
    if not order and len(positions) == 1 and "author_order" not in saved.protected:
        order = positions[0]
        form["author_order"] = order
        _write(form, "authors", authors)
        if source:
            saved.evidence.append(
                source.model_copy(
                    update={
                        "method": "derived",
                        "field": "author_order",
                        "value": order,
                    }
                )
            )
    if type(order) is not int or order < 1 or order > len(authors):
        return
    if positions and order not in positions:
        saved.conflicts["author_order"] = list(positions)
        return
    if not form.get("author_identity") and "author_identity" not in saved.protected:
        identity = "first_author" if order == 1 else "other_author"
        form["author_identity"] = identity
        if source:
            saved.evidence.append(
                source.model_copy(
                    update={
                        "method": "derived",
                        "field": "author_identity",
                        "value": identity,
                    }
                )
            )


def merge(
    user: User, form: dict[str, object], saved: Memory, evidence: Iterable[Evidence]
) -> None:
    by_field: dict[str, list[Evidence]] = defaultdict(list)
    for item in evidence:
        if item in saved.evidence and item.method != "student":
            continue
        by_field[item.field].append(item)
        if item not in saved.evidence:
            saved.evidence.append(item)
    for field in sorted(by_field, key=lambda key: key == "publication_status"):
        _choose(form, saved, field, by_field[field])
    if "author_order" in by_field:
        authors = names_from_form(form)
        order = _field(form, "author_order")
        if type(order) is not int or not 1 <= order <= len(authors):
            raise HTTPException(422, "本人作者顺序不在作者列表中")
        _write(form, "authors", authors)
    if (
        "author_identity" in by_field
        and form.get("author_identity") == "first_author"
        and _field(form, "author_order") != 1
    ):
        raise HTTPException(422, "第一作者的本人顺位应为 1")
    _self_author(user, form, saved)
    if not form.get("paper_metadata_version"):
        form["paper_metadata_version"] = 2
    if any(field in by_field for field in ("title", "authors", "doi", "article_url")):
        # The submit command will compute the canonical fingerprint again.
        form.pop("external_article", None)
        form.pop("external_article_key", None)


def required(
    form: dict[str, object], file_ids: list[str], reviewer: str | None
) -> list[str]:
    missing: list[str] = []
    if not string(form.get("title")):
        missing.append("title")
    authors = names_from_form(form)
    if not authors:
        missing.append("authors")
    order = _field(form, "author_order")
    if type(order) is not int or order not in range(1, len(authors) + 1):
        missing.append("author_order")
    identity = string(form.get("author_identity"))
    if identity not in AUTHOR_IDENTITIES or (identity == "first_author" and order != 1):
        missing.append("author_identity")
    if not doi(form.get("doi")) and not link(form.get("article_url")):
        missing.append("doi_or_article_url")
    status = string(form.get("publication_status"))
    if status not in STATUSES:
        missing.append("publication_status")
    elif not form.get(STATUS_DATE[status]):
        missing.append(STATUS_DATE[status])
    if not string(form.get("contribution")):
        missing.append("contribution")
    if not reviewer:
        missing.append("reviewer_id")
    if not file_ids:
        missing.append("file_ids")
    if not missing:
        try:
            validate_submission_form("paper", form, file_ids)
        except (TypeError, ValueError) as exc:
            missing.append(str(exc))
    return missing
