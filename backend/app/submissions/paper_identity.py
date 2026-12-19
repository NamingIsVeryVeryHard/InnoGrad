"""Check original bylines against frozen paper or patent metadata."""

import re
from collections.abc import Iterator
from typing import Any, cast
from unicodedata import normalize

from .forms import DOI_RE

_REFERENCES = re.compile(
    r"(?im)^\s*#*\s*(?:\d+\.?\s*)?(?:references\b|bibliography\b|参考文献)"
)
_DOI = re.compile(r"(?i)\b10\.\d{4,9}/[^\s，。；,]+")
_LABEL = re.compile(r"(?i)(?:doi\s*[:：]?\s*)?(?:https?://(?:dx\.)?doi\.org/)?")
_PUBLICATION_PREFIX = re.compile(
    r"(?i)^(?:published(?: online)?|online first|网络首发|在线发表)[.。,:：;；]?\s+(?=doi\b)"
)
_BYLINE = re.compile(r"(?i)^(?:authors?|作者)\s*[:：]\s*")
_INVENTORS = re.compile(r"(?i)^(?:[（(]72[）)]\s*)?(?:发明人|inventors?)\s*[:：]?\s*")
_SEPARATOR = re.compile(r"(?i)\s*(?:[,，、;；](?:\s*and\b)?|\band\b)\s*")


def _doi(value: str) -> str:
    if "://" in value:
        value = value.partition("?")[0].partition("#")[0]
    value = _LABEL.sub("", value.strip(), count=1).casefold().rstrip(".,;。；，")
    if value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value


def paper_doi(form: dict[str, Any]) -> str:
    value = form.get("doi") or form.get("article_url")
    if isinstance(value, str) and DOI_RE.fullmatch(doi := _doi(value)):
        return doi
    return ""


def _front_matter(
    blocks: list[dict[str, Any]], roles: dict[str, str], allowed: set[str]
) -> Iterator[tuple[str, dict[str, Any]]]:
    single = len(set(roles).union(b.get("file_id") for b in blocks)) == 1
    ended: set[str] = set()
    for block in blocks:
        file_id = block.get("file_id")
        text = block.get("text")
        if (
            not isinstance(file_id, str)
            or not isinstance(text, str)
            or file_id in ended
        ):
            continue
        role = roles.get(file_id, "other_proof")
        if role not in allowed and not (single and role == "other_proof"):
            continue
        if block.get("page_number") not in (None, 1):
            continue
        heading = _REFERENCES.search(text)
        if heading:
            ended.add(file_id)
            text = text[: heading.start()]
        yield (
            text,
            {
                "file_id": file_id,
                "page_number": block.get("page_number"),
                "paragraph_id": block.get("paragraph_id"),
            },
        )


def _check(
    rule: str, matches: bool | None, explanation: str, evidence: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "rule_id": "PAPER_LOCAL_" + rule,
        "conclusion": {
            True: "compliant",
            False: "non_compliant",
            None: "unable_to_determine",
        }[matches],
        "severity": "info" if matches else "blocking",
        "explanation": explanation,
        "evidence": evidence,
    }


def _doi_check(
    expected: str, blocks: list[dict[str, Any]], roles: dict[str, str]
) -> dict[str, Any] | None:
    candidates: dict[str, dict[str, Any]] = {}
    identified: str | None = None
    for text, location in _front_matter(
        blocks, roles, {"paper_fulltext", "article_page"}
    ):
        for line in text.splitlines():
            for match in _DOI.finditer(line):
                prefix = _PUBLICATION_PREFIX.sub("", line[: match.start()].strip())
                labelled = bool(prefix and _LABEL.fullmatch(prefix))
                value = _doi(prefix + match.group() if labelled else match.group())
                if len(value) > 300:
                    continue
                if labelled and (
                    not line[match.end() :].strip() or _DOI.search(line, match.end())
                ):
                    identified = value
                    candidates[value] = {
                        **location,
                        "quote": line.strip() if len(line) <= 2000 else match.group(),
                    }
                else:
                    candidates.setdefault(value, {**location, "quote": match.group()})
    if not identified:
        return None
    if len(candidates) != 1:
        return _check(
            "DOI",
            None,
            "无法从原文首页唯一确定本文 DOI。",
            list(candidates.values())[:2],
        )
    return _check(
        "DOI",
        identified == expected,
        f"表单 DOI 为 {expected}，原文 DOI 为 {identified}。",
        [candidates[identified]],
    )


def _name(value: str) -> str:
    return " ".join(normalize("NFKC", value).casefold().split())


def _distinct_comparable_names(student: str, listed: str) -> bool:
    if student == listed:
        return False
    if all(re.fullmatch(r"[a-z]{2,}(?: [a-z]{2,})+", n) for n in (student, listed)):
        return sorted(student.split()) != sorted(listed.split())
    return all(re.fullmatch(r"[\u3400-\u9fff]{2,6}", n) for n in (student, listed))


def _student_name_hint(
    student_name: str,
    byline: tuple[str, ...],
    order: int,
    source: dict[str, Any],
    *,
    patent: bool = False,
) -> list[dict[str, Any]]:
    student = _name(student_name)
    listed = byline[order - 1]
    if not _distinct_comparable_names(student, listed):
        return []
    label = "发明人" if patent else "作者"
    detail = f"原件第 {order} 位{label}的署名与账号姓名不同。"
    if student in byline:
        detail += f"与账号同名的{label}列在第 {byline.index(student) + 1} 位。"
    return [
        {
            "rule_id": ("PATENT" if patent else "PAPER") + "_LOCAL_STUDENT_NAME",
            "conclusion": "not_applicable",
            "severity": "suggestion",
            "explanation": detail,
            "suggestion": f"请核对本人{label}顺位。如使用其他署名，无需重复提交证明。",
            "evidence": [source],
            "limitations": [],
        }
    ]


def _bylines(text: str, names: set[str]) -> Iterator[tuple[list[str], str]]:
    # Only a complete, unambiguous permutation can establish the author's rank.
    pending: list[str] = []
    for line in text.splitlines(keepends=True):
        pending.append(line)
        if line.rstrip().endswith((",", "，", "、", ";", "；")):
            continue
        quote = "".join(pending).strip()
        pending.clear()
        if len(quote) > 2000:
            continue
        parts = _SEPARATOR.split(_BYLINE.sub("", quote))
        ordered = [_name(part.rstrip("0123456789¹²³⁴⁵⁶⁷⁸⁹*†‡ ")) for part in parts]
        if len(ordered) == len(names) and set(ordered) == names:
            yield ordered, quote


def paper_checks(
    form: dict[str, Any],
    blocks: list[dict[str, Any]],
    roles: dict[str, str],
    student_name: str = "",
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    if expected := paper_doi(form):
        check = _doi_check(expected, blocks, roles)
        if check:
            checks.append(check)

    order = form.get("author_order")
    if type(order) is not int or order < 1:
        return checks
    authors = form.get("authors")
    if not isinstance(authors, list):
        return checks
    entries = cast(list[object], authors)
    roster: dict[int, str] = {}
    for index, author in enumerate(entries, 1):
        if not isinstance(author, dict):
            return checks
        fields = cast(dict[str, object], author)
        name, rank = fields.get("name"), fields.get("order", index)
        if not isinstance(name, str) or not name.strip() or type(rank) is not int:
            return checks
        roster[rank] = _name(name)
    names = set(roster.values())
    if (
        order not in roster
        or len(names) != len(entries)
        or set(roster) != set(range(1, len(entries) + 1))
    ):
        return checks

    bylines: dict[tuple[str, ...], dict[str, Any]] = {}
    for text, location in _front_matter(
        blocks, roles, {"paper_fulltext", "article_page", "author_order_proof"}
    ):
        for byline, quote in _bylines(text, names):
            bylines[tuple(byline)] = {**location, "quote": quote}
    if len(bylines) == 1:
        byline_order, source = next(iter(bylines.items()))
        actual = byline_order.index(roster[order]) + 1
        matches = byline_order == tuple(roster[i] for i in range(1, len(roster) + 1))
        explanation = f"表单标为本人的第 {order} 位作者在原文署名中列第 {actual} 位。"
        if not matches and actual == order:
            explanation += "其他作者的排列与原文不一致，请按署名顺序填写。"
        checks.append(
            _check(
                "AUTHOR_ORDER",
                matches,
                explanation,
                [source],
            )
        )
        checks.extend(_student_name_hint(student_name, byline_order, order, source))
    elif bylines:
        checks.append(
            _check(
                "AUTHOR_ORDER",
                None,
                "原文署名顺序存在冲突。",
                list(bylines.values())[:2],
            )
        )
    return checks


def patent_checks(
    form: dict[str, Any],
    blocks: list[dict[str, Any]],
    roles: dict[str, str],
    student_name: str,
) -> list[dict[str, Any]]:
    order = form.get("inventor_order")
    inventors = form.get("inventors")
    if not student_name or type(order) is not int or not isinstance(inventors, str):
        return []
    names = [_name(name) for name in _SEPARATOR.split(inventors.replace("\n", ","))]
    if not 1 <= order <= len(names) or "" in names or len(set(names)) != len(names):
        return []
    bylines: dict[tuple[str, ...], dict[str, Any]] = {}
    for text, location in _front_matter(
        blocks,
        roles,
        {"patent_application", "patent_publication", "patent_certificate"},
    ):
        for line in text.splitlines():
            label = _INVENTORS.match(line.strip())
            if not label or len(line) > 2000:
                continue
            ordered = tuple(
                _name(name) for name in _SEPARATOR.split(line.strip()[label.end() :])
            )
            if len(ordered) == len(names) and set(ordered) == set(names):
                bylines[ordered] = {**location, "quote": line}
    if len(bylines) != 1:
        return []
    byline, source = next(iter(bylines.items()))
    return _student_name_hint(student_name, byline, order, source, patent=True)


def verified_first_author(form: dict[str, Any], local: list[dict[str, Any]]) -> bool:
    """Only a full matching byline proves an ordinary first-author claim."""
    return (
        form.get("author_identity") == "first_author"
        and form.get("author_order") == 1
        and not any(check["rule_id"] == "PAPER_LOCAL_STUDENT_NAME" for check in local)
        and any(
            check["rule_id"] == "PAPER_LOCAL_AUTHOR_ORDER"
            and check["conclusion"] == "compliant"
            for check in local
        )
    )
