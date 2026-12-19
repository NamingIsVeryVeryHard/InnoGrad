"""仅以冻结成果和年报原文核对明确陈述，不把关联本身当作审核通过依据。"""

import re
from dataclasses import dataclass, field
from typing import Any
from unicodedata import normalize

from .paper_identity import paper_doi

RULE_PREFIX = "ANNUAL_REF_"
_NAMES = {
    "paper": "title",
    "patent": "title",
    "software_copyright": "software_name",
    "research_project": "project_name",
    "competition": "competition_name",
    "exchange": "activity_name",
}
_FACTS = {
    "paper": ("doi", "publication_status", "author_order", "author_identity"),
    "patent": (
        "patent_type",
        "application_number",
        "applicant",
        "inventors",
        "inventor_order",
        "application_date",
        "patent_status",
        "publication_number",
        "publication_date",
        "grant_number",
        "grant_date",
    ),
    "competition": ("award_level", "award_date", "organizer", "my_role"),
    "software_copyright": (
        "version",
        "registration_status",
        "registration_date",
        "registration_number",
    ),
    "research_project": ("student_role", "completion_date", "stage_deliverables"),
    "exchange": ("activity_date", "end_date", "participation_mode"),
}
_STATUS = {"submitted": "投稿", "accepted": "录用", "published": "发表"}
_PATENT_STATUS = {
    "applied": "申请",
    "preliminary": "初审",
    "published": "公开",
    "granted": "授权",
}
_PATENT_NUMBER = re.compile(
    r"(申请号|公开号|授权(?:公告)?号|专利号)\s*[:为]?\s*([a-z0-9][a-z0-9.-]{3,})"
)
_NUMBER_FIELDS = {
    "申请号": "application_number",
    "公开号": "publication_number",
    "授权号": "grant_number",
    "授权公告号": "grant_number",
    "专利号": "grant_number",
}
_PATENT_STAGE = re.compile(
    r"(?:已(?:经|通过|获|获得)?|状态\s*[:为]\s*|目前仅)(申请|初审|公开|授权)(?!号|日|中)"
)
_DOI = re.compile(r"(?<![a-z0-9])10\.\d{4,9}/[a-z0-9._+()/:;-]+")
_STAGE = re.compile(
    r"(?:已(?:经|正式|被)?|状态\s*[:为]\s*|目前仅)(投稿|录用|发表)(?!中)"
)
_ORDER = re.compile(
    r"(?:本人|我)\s*(?:为|是|作为|系)?\s*第([一二三四五六七八九十]|[1-9]\d*)位?(?:作者|发明人)"
    r"|(?:本人)?(?:作者|发明人)(?:顺位|排序|顺序|排名|位次)\s*[:为]?\s*第?([一二三四五六七八九十]|[1-9]\d*)(?![一二三四五六七八九十\d./~至到-])"
)
_UNCERTAIN = re.compile(
    r"计划|拟|预计|预期|明年|下一年|下年度|未来|准备|希望|争取|目标|如果|尚无|未能|并未|不是|例如|另外|另一|其他|多篇|将于|尚未|并非|是否|未曾|没有|假设|[?？]"
)
_TITLE = re.compile(r"《([^《》\n]{1,500})》")
_ACHIEVEMENT = re.compile(
    r"^(?:本人)?(?:论文|专利|软著|软件著作权|科研项目|竞赛|学术交流)(?:题目|名称|题名)?\s*:?\s*$"
    r"|投稿|录用|发表|申请.{0,6}专利|专利.{0,10}(?:申请|初审|公开|授权)|获(?:得)?授权"
    r"|(?:登记|获批|取得).{0,8}(?:软著|软件著作权)|(?:软著|软件著作权).{0,8}登记"
    r"|(?:参与|主持|完成|获批).{0,6}项目|(?:竞赛|比赛).{0,10}获|(?:参加|出席).{0,6}(?:会议|学术交流)"
)
_EXCLUDED = re.compile(
    r"参考文献|引用|阅读|他人|导师|同学|尚在|未[发获申录投]|未予|取消|撤回|拒稿|将[发申投]|打算"
)
_SECTION_END = re.compile(
    r"[#\s一二三四五六七八九十\d.、()]*"
    r"(?:参考文献|references|bibliography|(?:下一?|来)(?:学年|年度|年)(?:工作|研究|科研)?计划)\s*:?"
)


def _text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(normalize("NFKC", value).casefold().split())


def _title_in_line(title: str, text: str) -> bool:
    if not title or title not in text:
        return False
    if "《" in text:
        return f"《{title}》" in text
    return len(title) >= 4 and bool(
        re.search(r"(?<![a-z0-9])" + re.escape(title) + r"(?![a-z0-9])", text)
    )


def reference_context(references: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """仅投影核对所需字段，保留冻结版本标识。"""
    result: dict[str, dict[str, Any]] = {}
    for ref in references:
        if ref.get("recognition") != "archived":
            continue
        kind = ref["kind"]
        form: dict[str, Any] = ref["form"]
        title = form.get(_NAMES[kind]) or form.get("title")
        row: dict[str, Any] = {
            "submission_id": ref["submission_id"],
            "version_id": ref["version_id"],
            "kind": kind,
            "title": title.strip() if isinstance(title, str) else "",
        }
        for key in _FACTS[kind]:
            value = form.get(key)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                row[key] = value
        if kind == "paper" and not row.get("doi") and (doi := paper_doi(form)):
            row["doi"] = doi
        if result.setdefault(ref["submission_id"], row) != row:
            raise ValueError("同一引用成果的冻结版本不一致")
    return list(result.values())


def _claims(text: str, row: dict[str, Any]) -> dict[str, str]:
    if (
        row["kind"] not in ("paper", "patent")
        or _UNCERTAIN.search(text)
        or "。" in text.rstrip("。")
    ):
        return {}
    claims: dict[str, str] = {}
    patent = row["kind"] == "patent"
    person = "发明人" if patent else "作者"
    stages = (_PATENT_STAGE if patent else _STAGE).findall(text)
    if patent and len(stages) == 1:
        claims["专利状态"] = stages[0]
    elif not patent and stages and len(re.findall("投稿|录用|发表", text)) == 1:
        claims["论文状态"] = stages[0]
    order = _ORDER.search(text)
    if (
        order
        and person in order[0]
        and text.count(person) == 1
        and not re.search("共同|导师|他人", text)
    ):
        value = order[1] or order[2]
        if not value.isdigit():
            value = str("一二三四五六七八九十".index(value) + 1)
        if value != "1" or row.get("author_identity") != "co_first_author":
            claims[f"本人{person}顺位"] = value
    return claims


@dataclass
class _Findings:
    note: str = "未在年报中定位到明确提及。"
    claims: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)

    def record(self, label: str, value: str, source: dict[str, Any]) -> None:
        self.claims.setdefault(label, {}).setdefault(value, source)


def _identifiers(text: str) -> set[tuple[str, str]]:
    identifiers = {
        (label, number.rstrip(".")) for label, number in _PATENT_NUMBER.findall(text)
    }
    for doi in _DOI.findall(text):
        doi = doi.rstrip(".,;:")
        if doi.endswith(")") and doi.count(")") > doi.count("("):
            doi = doi[:-1]
        identifiers.add(("DOI", doi))
    return identifiers


def _recounts_earlier_stage(label: str, value: str, archived: str, quote: str) -> bool:
    if label not in ("论文状态", "专利状态") or re.search("状态|目前仅", quote):
        return False
    stages = list((_STATUS if label == "论文状态" else _PATENT_STATUS).values())
    return stages.index(value) < stages.index(archived)


def reference_checks(
    references: list[dict[str, Any]], blocks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    rows = reference_context(references)
    titles = [_text(row["title"]) for row in rows]
    identifiers = [
        {
            "DOI": paper_doi(row),
            **{label: _text(row.get(key)) for label, key in _NUMBER_FIELDS.items()},
        }
        for row in rows
    ]
    findings = [_Findings() for _ in rows]
    unregistered: dict[str, dict[str, Any]] = {}
    ended: set[str] = set()
    for block in blocks:
        if block["file_id"] in ended:
            continue
        for line in block["text"].splitlines():
            text = _text(line)
            if not text or len(line) > 2000:
                continue
            if _SECTION_END.fullmatch(text):
                ended.add(block["file_id"])
                break
            source = {
                "file_id": block["file_id"],
                "page_number": block["page_number"],
                "paragraph_id": block["paragraph_id"],
                "quote": line,
            }
            ids = _identifiers(text)
            by_title = {
                i for i, title in enumerate(titles) if _title_in_line(title, text)
            }
            by_id = {
                i
                for i, known in enumerate(identifiers)
                if any(known[label] == value for label, value in ids)
            }
            candidates = by_id if ids else by_title
            title = _TITLE.search(line)
            statement = _TITLE.sub(" ", text)
            if (
                not by_title
                and not by_id
                and (title or ids and re.search(r"本人|我|论文|专利", statement))
                and text.count("《") <= 1
                and len(ids) <= 1
                and _ACHIEVEMENT.search(statement)
                and not _UNCERTAIN.search(statement)
                and not _EXCLUDED.search(statement)
                and "。" not in statement.rstrip("。")
            ):
                name = title[1] if title else next(iter(ids))[1]
                unregistered.setdefault(
                    _text(name),
                    {
                        "rule_id": RULE_PREFIX
                        + f"UNREGISTERED_{len(unregistered) + 1}",
                        "conclusion": "not_applicable",
                        "severity": "suggestion",
                        "explanation": f"年报提到的《{name[:500]}》未匹配到本次关联的已归档成果。",
                        "suggestion": "如已登记，请核对关联记录。如尚未登记，可在成果管理中补充登记。",
                        "evidence": [source],
                        "limitations": [],
                    },
                )
            if (
                len(candidates) != 1
                or len(ids) != len({label for label, _ in ids})
                or (ids and by_title and not by_id & by_title)
                or ("《" in text and not by_title)
                or len({titles[j] for j in by_title}) > 1
                or text.count("《") > 1
            ):
                for j in by_title | by_id:
                    findings[j].note = "原文涉及多项成果或标识不一致，无法唯一对应。"
                if (
                    len(by_title | by_id) == 1
                    and text.count("《") == 1
                    and len(ids) == 1
                    and not _UNCERTAIN.search(text)
                    and not _EXCLUDED.search(statement)
                ):
                    j = next(iter(by_title | by_id))
                    if by_title and not by_id:
                        label, value = next(iter(ids))
                        findings[j].record(label, value, source)
                    elif title and not by_title and by_id:
                        findings[j].record("题名", title[1], source)
                continue
            i = next(iter(candidates))
            findings[i].note = "已定位相关原文，缺少可唯一核对的明确陈述。"
            statement = text.replace(titles[i], " ") if titles[i] else text
            if not _UNCERTAIN.search(statement) and not _EXCLUDED.search(statement):
                for label, value in ids:
                    if identifiers[i][label] != value:
                        findings[i].record(label, value, source)
            for label, value in _claims(statement, rows[i]).items():
                findings[i].record(label, value, source)

    checks: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        expected: dict[str, str | None] = {
            "题名": row["title"],
            **identifiers[i],
            "论文状态": _STATUS.get(row.get("publication_status", "")),
            "本人作者顺位": str(row.get("author_order", "")),
            "专利状态": _PATENT_STATUS.get(row.get("patent_status", "")),
            "本人发明人顺位": str(row.get("inventor_order", "")),
        }
        for rank in ("本人作者顺位", "本人发明人顺位"):
            if not re.fullmatch(r"[1-9]\d*", expected[rank] or ""):
                expected[rank] = None
        differences: list[str] = []
        conflicting_claim = False
        evidence: list[dict[str, Any]] = []
        for label, values in findings[i].claims.items():
            if len(values) != 1 or not expected[label]:
                continue
            value, source = next(iter(values.items()))
            if _recounts_earlier_stage(
                label, value, str(expected[label]), source["quote"]
            ):
                continue
            if value != expected[label]:
                if label in ("论文状态", "本人作者顺位", "本人发明人顺位"):
                    conflicting_claim = True
                differences.append(
                    f"{label}年报为“{value[:500]}”，归档为“{str(expected[label])[:500]}”"
                )
            if source not in evidence:
                evidence.append(source)
        if differences:
            note = "；".join(differences)
        elif evidence:
            note = "原文中可核对的陈述与归档记录一致。"
        else:
            note = findings[i].note
        checks.append(
            {
                "rule_id": RULE_PREFIX + row["submission_id"],
                "conclusion": "non_compliant"
                if conflicting_claim
                else "compliant"
                if evidence and not differences
                else "not_applicable",
                "severity": "suggestion" if differences else "info",
                "explanation": f"引用成果《{row['title'][:500] or identifiers[i]['DOI'][:300] or '未命名'}》：{note}",
                "evidence": evidence,
                "suggestion": "请核对年报与归档记录，说明差异或补充对应原件。"
                if conflicting_claim
                else "请核对年报与归档记录。如有新进展，可更新成果登记。"
                if differences
                else "",
                "limitations": [],
            }
        )
    return [*checks, *unregistered.values()]


def merge_order_issues(
    issues: dict[str, dict[str, Any]], references: list[dict[str, Any]]
) -> None:
    """同一原句的署名顺位矛盾只需学生回应一次。报告仍保留两项核验。"""
    order_rule = re.compile(
        r"(?:paper_)?author_order(?:_match|_mismatch|_conflict)?", re.IGNORECASE
    )
    candidates = [
        rule
        for rule, issue in issues.items()
        if order_rule.fullmatch(rule)
        and issue["state"] == "needs_evidence"
        and not issue.get("student_note")
        and not issue.get("issue_kind")
        and len(issue["evidence"]) == 1
    ]
    if not candidates:
        return
    for row in reference_context(references):
        local = issues.get(RULE_PREFIX + row["submission_id"])
        if not local or row["kind"] != "paper" or len(local["evidence"]) != 1:
            continue
        source = local["evidence"][0]
        text = _text(source["quote"]).replace(_text(row["title"]), " ")
        rank = _claims(text, row).get("本人作者顺位")
        if not rank or not row.get("author_order") or rank == str(row["author_order"]):
            continue
        for rule in candidates:
            if rule not in issues:
                continue
            cited = issues[rule]["evidence"][0]
            if all(
                cited.get(k) == source.get(k)
                for k in ("file_id", "page_number", "paragraph_id", "quote")
            ):
                del issues[rule]
