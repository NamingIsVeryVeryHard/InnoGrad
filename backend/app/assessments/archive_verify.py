"""Archived achievement fact extraction and scholarship verification.

Extracts explicit, verifiable facts from archived competition and paper
references without guessing missing tiers, applies verified facts to prevent
overestimation, and reports concrete blocking reasons when declarations or
frozen scoring snapshots conflict with or cannot be verified from archives.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

PaperGrade = Literal[
    "Nature/Science/Cell",
    "Nature子刊",
    "CCF-A",
    "SCI/SSCI一区",
    "CCF-B",
    "SCI/SSCI二区",
    "CCF-C",
    "SCI/SSCI三区",
    "其他SCI/EI/核心",
    "其他正式论文",
]
PaperStatus = Literal[
    "published", "accepted", "submitted", "revision", "preprint", "unknown"
]
PaperType = Literal["long", "short", "findings"]
PaperRole = Literal[
    "first",
    "advisor_first",
    "cofirst",
    "corresponding",
    "co_corresponding",
    "second",
    "third",
    "other",
]
PaperAffiliation = Literal["ecnu", "other", "unknown"]

CompetitionLevel = Literal["national", "provincial", "school", "institute", "unknown"]
CompetitionAward = Literal["first", "second", "third", "other", "unknown"]
CompetitionRole = Literal["individual", "leader", "core", "member", "unknown"]

ALL_ACHIEVEMENT_KINDS: frozenset[str] = frozenset(
    {
        "paper",
        "software_copyright",
        "research_project",
        "competition",
        "exchange",
        "patent",
    }
)

_PAPER_GRADES: dict[str, PaperGrade] = {
    "Nature/Science/Cell": "Nature/Science/Cell",
    "Nature子刊": "Nature子刊",
    "CCF-A": "CCF-A",
    "SCI/SSCI一区": "SCI/SSCI一区",
    "CCF-B": "CCF-B",
    "SCI/SSCI二区": "SCI/SSCI二区",
    "CCF-C": "CCF-C",
    "SCI/SSCI三区": "SCI/SSCI三区",
    "其他SCI/EI/核心": "其他SCI/EI/核心",
    "其他正式论文": "其他正式论文",
}
_PAPER_STATUSES: dict[str, PaperStatus] = {
    "published": "published",
    "accepted": "accepted",
    "submitted": "submitted",
    "revision": "revision",
    "preprint": "preprint",
    "unknown": "unknown",
}
_PAPER_TYPES: dict[str, PaperType] = {
    "long": "long",
    "short": "short",
    "findings": "findings",
}
_PAPER_AFFILIATIONS: dict[str, PaperAffiliation] = {
    "ecnu": "ecnu",
    "other": "other",
}
_PAPER_STATUS_RANK: dict[str, int] = {"published": 3, "accepted": 2, "submitted": 1}

_COMP_LEVEL_PATTERNS: tuple[tuple[CompetitionLevel, re.Pattern[str]], ...] = (
    (
        "national",
        re.compile(r"国家级|国家(?:特|一|二|三|优|金|银|铜|级)|全国|国赛"),
    ),
    (
        "provincial",
        re.compile(
            r"省部级|省级|省(?:特|一|二|三|优|金|银|铜|级)|省赛|市级|市(?:特|一|二|三|优|金|银|铜|级)"
        ),
    ),
    (
        "school",
        re.compile(r"校级|校(?:特|一|二|三|优|金|银|铜|级)|校赛|学校级"),
    ),
    (
        "institute",
        re.compile(
            r"院级|学院级|学部级|研究院级|系级|院(?:特|一|二|三|优|金|银|铜|级)|院赛"
        ),
    ),
)

_COMP_AWARD_PATTERNS: tuple[tuple[CompetitionAward, re.Pattern[str]], ...] = (
    ("first", re.compile(r"特等奖|一等奖|金奖|第一名|第1名|冠军")),
    ("second", re.compile(r"二等奖|银奖|第二名|第2名|亚军")),
    ("third", re.compile(r"三等奖|铜奖|第三名|第3名|季军")),
    (
        "other",
        re.compile(
            r"优秀奖|优胜奖|鼓励奖|入围奖|单项奖|纪念奖|参与奖|成功参赛奖|提名奖|佳作奖"
        ),
    ),
)

_COMP_NEGATED_LEADER_RE = re.compile(
    r"(?:非|不是|并非|未担任|没有担任|协助|配合|辅助|帮助|跟随|在.{0,4}指导下)"
    r"(?:队长|第一负责人|项目负责人|团队负责人|主负责人|负责人|领队|组长|牵头人)"
)
_COMP_ROLE_PATTERNS: tuple[tuple[CompetitionRole, re.Pattern[str]], ...] = (
    (
        "individual",
        re.compile(r"独立参赛|个人参赛|独立完成|个人项目|单人参赛|唯一参赛"),
    ),
    (
        "leader",
        re.compile(
            r"(?<!副)队长|第一负责人|项目负责人|团队负责人|主负责人|(?<!副)负责人|领队|(?<!副)组长|牵头人"
        ),
    ),
    (
        "core",
        re.compile(
            r"核心成员|主要成员|主力成员|骨干成员|副队长|副组长|主要完成人|第二负责人"
        ),
    ),
    (
        "member",
        re.compile(r"普通成员|参与成员|一般成员|团队成员|队员|参赛成员|成员|参与者"),
    ),
)


def normalized_key(title: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", title).casefold())


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _positive_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    return None


def _as_mapping(value: object) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        return {}
    raw = cast(Mapping[object, object], value)
    return {k: v for k, v in raw.items() if isinstance(k, str)}


def _as_list(value: object) -> list[object]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(cast(Sequence[object], value))
    return []


def allowed_reference_kinds(
    requirements: Mapping[str, object] | None,
) -> frozenset[str] | None:
    if not requirements or not any(
        requirements.get(key) is not None
        for key in ("reference_kinds", "reference_start", "reference_end")
    ):
        return None
    raw_kinds = requirements.get("reference_kinds")
    if raw_kinds is None:
        return ALL_ACHIEVEMENT_KINDS
    if isinstance(raw_kinds, (list, tuple, set, frozenset)):
        return frozenset(
            item for item in cast(Iterable[object], raw_kinds) if isinstance(item, str)
        )
    return frozenset()


@dataclass(frozen=True)
class ArchivedCompetitionFact:
    key: str
    level: CompetitionLevel | None
    award: CompetitionAward | None
    role: CompetitionRole | None
    team_size: int | None
    conflict: bool = False


@dataclass(frozen=True)
class ArchivedPaperFact:
    key: str
    status: PaperStatus | None
    grade: PaperGrade | None
    role: PaperRole | None
    author_order: int | None
    author_count: int | None
    venue: str
    paper_type: PaperType | None
    affiliation: PaperAffiliation | None
    conflict: bool = False
    dois: frozenset[str] = frozenset()


def parse_competition_level(award_level: str) -> CompetitionLevel | None:
    text = award_level.strip()
    if not text:
        return None
    matched: list[CompetitionLevel] = [
        lvl for lvl, pat in _COMP_LEVEL_PATTERNS if pat.search(text)
    ]
    return matched[0] if len(matched) == 1 else None


def parse_competition_award(award_level: str) -> CompetitionAward | None:
    text = award_level.strip()
    if not text:
        return None
    matched: list[CompetitionAward] = [
        award for award, pat in _COMP_AWARD_PATTERNS if pat.search(text)
    ]
    return matched[0] if len(matched) == 1 else None


def parse_competition_role(
    my_role: str, team_size: int | None
) -> CompetitionRole | None:
    text = _COMP_NEGATED_LEADER_RE.sub("", my_role.strip())
    if not text:
        return None
    matched: list[CompetitionRole] = [
        role for role, pat in _COMP_ROLE_PATTERNS if pat.search(text)
    ]
    if len(matched) != 1:
        return None
    role = matched[0]
    if role == "individual" and team_size is not None and team_size > 1:
        return None
    return role


def extract_competition_fact(
    fields: Mapping[str, object],
) -> ArchivedCompetitionFact | None:
    key = normalized_key(
        _text(fields.get("competition_name")) or _text(fields.get("title"))
    )
    if not key:
        return None
    team_size = _positive_int(fields.get("team_size"))
    if team_size is None:
        members = _as_list(fields.get("team_members"))
        if members:
            team_size = len(members)
    award_level = _text(fields.get("award_level"))
    my_role = _text(fields.get("my_role"))
    return ArchivedCompetitionFact(
        key=key,
        level=parse_competition_level(award_level),
        award=parse_competition_award(award_level),
        role=parse_competition_role(my_role, team_size),
        team_size=team_size,
    )


def _merge_competition_facts(
    prev: ArchivedCompetitionFact, curr: ArchivedCompetitionFact
) -> ArchivedCompetitionFact:
    conflict = (
        prev.conflict
        or curr.conflict
        or prev.level != curr.level
        or prev.award != curr.award
        or prev.role != curr.role
        or prev.team_size != curr.team_size
    )
    return ArchivedCompetitionFact(
        key=prev.key,
        level=prev.level if prev.level == curr.level else None,
        award=prev.award if prev.award == curr.award else None,
        role=prev.role if prev.role == curr.role else None,
        team_size=prev.team_size if prev.team_size == curr.team_size else None,
        conflict=conflict,
    )


def _derive_paper_role(
    identity: str, author_order: int | None
) -> tuple[PaperRole | None, bool]:
    if identity == "first_author":
        if author_order is None or author_order == 1:
            return "first", False
        return None, True
    if identity == "co_first_author":
        return "cofirst", False
    if identity == "corresponding_author":
        return "corresponding", False
    if identity == "other_author":
        if author_order == 2:
            return "second", False
        if author_order == 3:
            return "third", False
        if author_order is not None and author_order >= 4:
            return "other", False
        return None, True
    if identity:
        return None, True
    if author_order == 1:
        return "first", False
    if author_order == 2:
        return "second", False
    if author_order == 3:
        return "third", False
    if author_order is not None and author_order >= 4:
        return "other", False
    return None, False


def extract_paper_fact(fields: Mapping[str, object]) -> ArchivedPaperFact | None:
    from ..submissions.paper_identity import paper_doi

    key = normalized_key(_text(fields.get("title")))
    if not key:
        return None
    raw_status = _text(fields.get("publication_status"))
    status = _PAPER_STATUSES.get(raw_status)
    raw_grade = _text(fields.get("grade"))
    grade = _PAPER_GRADES.get(raw_grade)
    raw_order = fields.get("author_order")
    author_order = _positive_int(raw_order)
    if (
        author_order is None
        and isinstance(raw_order, str)
        and raw_order.strip().isdigit()
    ):
        parsed = int(raw_order.strip())
        if parsed >= 1:
            author_order = parsed
    authors = _as_list(fields.get("authors"))
    author_count = len(authors) if authors else None
    identity = _text(fields.get("author_identity"))
    role, role_conflict = _derive_paper_role(identity, author_order)
    venue = _text(fields.get("journal")) or _text(fields.get("venue"))
    paper_type = _PAPER_TYPES.get(_text(fields.get("paper_type")))
    affiliation = _PAPER_AFFILIATIONS.get(_text(fields.get("affiliation")))
    doi = paper_doi(dict(fields))
    return ArchivedPaperFact(
        key=key,
        dois=frozenset([doi]) if doi else frozenset(),
        status=status,
        grade=grade,
        role=role,
        author_order=author_order,
        author_count=author_count,
        venue=venue,
        paper_type=paper_type,
        affiliation=affiliation,
        conflict=role_conflict,
    )


def _merge_paper_facts(
    prev: ArchivedPaperFact, curr: ArchivedPaperFact
) -> ArchivedPaperFact:
    prev_rank = _PAPER_STATUS_RANK.get(prev.status or "", 0)
    curr_rank = _PAPER_STATUS_RANK.get(curr.status or "", 0)
    status = curr.status if curr_rank > prev_rank else prev.status
    grade = prev.grade if prev.grade == curr.grade else (prev.grade or curr.grade)
    grade_conflict = bool(prev.grade and curr.grade and prev.grade != curr.grade)
    if grade_conflict:
        grade = None
    role = prev.role if prev.role == curr.role else (prev.role or curr.role)
    role_conflict = bool(prev.role and curr.role and prev.role != curr.role)
    if role_conflict:
        role = None
    order = (
        prev.author_order
        if prev.author_order == curr.author_order
        else (prev.author_order or curr.author_order)
    )
    order_conflict = bool(
        prev.author_order
        and curr.author_order
        and prev.author_order != curr.author_order
    )
    if order_conflict:
        order = None
    venue = prev.venue or curr.venue
    venue_conflict = bool(
        prev.venue
        and curr.venue
        and normalized_key(prev.venue) != normalized_key(curr.venue)
    )
    paper_type = (
        prev.paper_type
        if prev.paper_type == curr.paper_type
        else (prev.paper_type or curr.paper_type)
    )
    type_conflict = bool(
        prev.paper_type and curr.paper_type and prev.paper_type != curr.paper_type
    )
    if type_conflict:
        paper_type = None
    affiliation = (
        prev.affiliation
        if prev.affiliation == curr.affiliation
        else (prev.affiliation or curr.affiliation)
    )
    aff_conflict = bool(
        prev.affiliation and curr.affiliation and prev.affiliation != curr.affiliation
    )
    if aff_conflict:
        affiliation = None
    return ArchivedPaperFact(
        key=prev.key,
        dois=prev.dois | curr.dois,
        status=status,
        grade=grade,
        role=role,
        author_order=order,
        author_count=prev.author_count or curr.author_count,
        venue=venue,
        paper_type=paper_type,
        affiliation=affiliation,
        conflict=(
            prev.conflict
            or curr.conflict
            or len(prev.dois | curr.dois) > 1
            or grade_conflict
            or role_conflict
            or order_conflict
            or venue_conflict
            or type_conflict
            or aff_conflict
        ),
    )


def scholarship_prefill(kind: str, fields: Mapping[str, object]) -> dict[str, object]:
    """Expose only assessment fields supported by the selected archived version."""
    values: dict[str, object]
    if kind == "paper" and (paper := extract_paper_fact(fields)):
        doi = _text(fields.get("doi"))
        values = {
            "title": fields["title"],
            "venue": paper.venue,
            "role": paper.role,
            "status": paper.status,
            "affiliation": paper.affiliation,
            "grade": paper.grade,
            "paper_type": paper.paper_type,
            "source_url": _text(fields.get("article_url"))
            or (f"https://doi.org/{doi}" if doi else ""),
        }
    elif kind == "competition" and (comp := extract_competition_fact(fields)):
        values = {
            "name": fields.get("competition_name") or fields.get("title"),
            "level": comp.level,
            "award": comp.award,
            "role": comp.role,
            "team_size": comp.team_size,
        }
    elif kind == "software_copyright":
        return {
            "registered": fields.get("registration_status") == "registered"
            and bool(normalized_key(_text(fields.get("registration_number"))))
        }
    elif kind == "patent":
        return {"patent_status": fields.get("patent_status")}
    else:
        return {}
    return {key: value for key, value in values.items() if value not in (None, "")}


def archived_patent_counts(
    refs: Sequence[Mapping[str, object]] | None,
    allowed_kinds: frozenset[str],
) -> tuple[int, int]:
    """Count each application once at its highest archived stage."""
    if "patent" not in allowed_kinds:
        return 0, 0
    preliminary: set[str] = set()
    applied: set[str] = set()
    for ref in refs or ():
        if ref.get("kind") != "patent" or ref.get("recognition") != "archived":
            continue
        fields = _as_mapping(ref.get("form"))
        number = _text(fields.get("application_number")).casefold()
        if not number:
            continue
        status = fields.get("patent_status")
        if status in ("preliminary", "published", "granted"):
            preliminary.add(number)
        elif status == "applied":
            applied.add(number)
    return len(preliminary), len(applied - preliminary)


def collect_archived_facts(
    refs: Sequence[Mapping[str, object]] | None,
    allowed_kinds: frozenset[str] | None,
) -> tuple[dict[str, ArchivedPaperFact], dict[str, ArchivedCompetitionFact], set[str]]:
    papers: dict[str, ArchivedPaperFact] = {}
    competitions: dict[str, ArchivedCompetitionFact] = {}
    software_regs: set[str] = set()
    for ref in refs or ():
        if ref.get("recognition") != "archived":
            continue
        kind = _text(ref.get("kind"))
        if allowed_kinds is not None and kind not in allowed_kinds:
            continue
        fields = _as_mapping(ref.get("form"))
        if not fields:
            continue
        if kind == "paper":
            fact = extract_paper_fact(fields)
            if fact is not None:
                prev = papers.get(fact.key)
                papers[fact.key] = (
                    fact if prev is None else _merge_paper_facts(prev, fact)
                )
        elif kind == "competition":
            fact = extract_competition_fact(fields)
            if fact is not None:
                prev = competitions.get(fact.key)
                competitions[fact.key] = (
                    fact if prev is None else _merge_competition_facts(prev, fact)
                )
        elif (
            kind == "software_copyright"
            and _text(fields.get("registration_status")) == "registered"
        ):
            reg = normalized_key(_text(fields.get("registration_number")))
            if reg:
                software_regs.add(reg)
    return papers, competitions, software_regs


def _paper_role_matches(declared_role: str, archived_role: PaperRole) -> bool:
    if declared_role == archived_role:
        return True
    # Conservative lower claim when archive schema cannot distinguish co-corresponding.
    return archived_role == "corresponding" and declared_role == "co_corresponding"


def _audit_competition_item(
    item: Mapping[str, object],
    fact: ArchivedCompetitionFact,
    *,
    is_scored: bool,
    reasons: list[str],
) -> None:
    if fact.conflict or fact.level is None or fact.award is None or fact.role is None:
        reasons.append("已归档竞赛的层次、奖级或本人角色无法可靠判定，需人工复核")
    declared_level = _text(item.get("level"))
    declared_award = _text(item.get("award"))
    declared_role = _text(item.get("role"))
    declared_size = _positive_int(item.get("team_size"))

    if fact.level is not None and declared_level not in ("", "unknown"):
        if declared_level != fact.level:
            reasons.append(
                "预评分竞赛字段与已归档成果记录不一致，需人工复核"
                if is_scored
                else "申报竞赛层次与已归档成果记录冲突"
            )
    elif is_scored and fact.level is None and declared_level not in ("", "unknown"):
        reasons.append("预评分竞赛字段与已归档成果记录不一致，需人工复核")

    if fact.award is not None and declared_award not in ("", "unknown"):
        if declared_award != fact.award:
            reasons.append(
                "预评分竞赛字段与已归档成果记录不一致，需人工复核"
                if is_scored
                else "申报竞赛获奖等级与已归档成果记录冲突"
            )
    elif is_scored and fact.award is None and declared_award not in ("", "unknown"):
        reasons.append("预评分竞赛字段与已归档成果记录不一致，需人工复核")

    if fact.role is not None and declared_role not in ("", "unknown"):
        if declared_role != fact.role:
            reasons.append(
                "预评分竞赛字段与已归档成果记录不一致，需人工复核"
                if is_scored
                else "申报竞赛本人角色与已归档成果记录冲突"
            )
    elif is_scored and fact.role is None and declared_role not in ("", "unknown"):
        reasons.append("预评分竞赛字段与已归档成果记录不一致，需人工复核")

    if fact.team_size is not None:
        if declared_size is not None and declared_size != fact.team_size:
            reasons.append(
                "预评分竞赛字段与已归档成果记录不一致，需人工复核"
                if is_scored
                else "申报竞赛团队人数与已归档成果记录冲突"
            )
        if declared_role == "individual" and fact.team_size > 1:
            reasons.append(
                "预评分竞赛字段与已归档成果记录不一致，需人工复核"
                if is_scored
                else "申报竞赛本人角色与已归档成果记录冲突"
            )


def _audit_paper_item(
    item: Mapping[str, object],
    fact: ArchivedPaperFact,
    *,
    is_scored: bool,
    reasons: list[str],
) -> None:
    declared_status = _text(item.get("status"))
    declared_grade = _text(item.get("grade"))
    declared_role = _text(item.get("role"))
    declared_venue = _text(item.get("venue"))
    declared_type = _text(item.get("paper_type"))
    declared_affiliation = _text(item.get("affiliation"))
    declared_cofirst = _positive_int(item.get("cofirst_count"))

    if fact.status is None or fact.status == "unknown":
        reasons.append("已归档论文发表状态无法可靠判定，需人工复核")
    elif declared_status not in ("", "unknown") and declared_status != fact.status:
        reasons.append(
            "预评分论文信息与已归档成果记录不一致，需人工复核"
            if is_scored
            else "申报论文发表状态与已归档成果记录冲突"
        )

    if fact.grade is None:
        reasons.append("已归档论文未记录学术层级，无法自动核验论文等级，需人工复核")
    elif declared_grade and declared_grade != fact.grade:
        reasons.append(
            "预评分论文信息与已归档成果记录不一致，需人工复核"
            if is_scored
            else "申报论文学术层级与已归档成果记录冲突"
        )

    if fact.conflict or fact.role is None:
        reasons.append("已归档论文作者角色无法可靠判定，需人工复核")
    elif declared_role and not _paper_role_matches(declared_role, fact.role):
        reasons.append(
            "预评分论文信息与已归档成果记录不一致，需人工复核"
            if is_scored
            else "申报论文作者角色与已归档成果记录冲突"
        )

    if declared_role == "cofirst" and declared_cofirst is not None:
        if fact.author_order is not None and declared_cofirst < fact.author_order:
            reasons.append("申报论文共同一作人数与已归档作者顺位冲突")
        if fact.author_count is not None and declared_cofirst > fact.author_count:
            reasons.append("申报论文共同一作人数超出已归档作者总数")

    if (
        not is_scored
        and fact.venue
        and declared_venue
        and normalized_key(fact.venue) != normalized_key(declared_venue)
    ):
        reasons.append("申报论文期刊或会议名称与已归档成果记录冲突")

    if (
        fact.paper_type is not None
        and declared_type
        and declared_type != fact.paper_type
    ):
        reasons.append(
            "预评分论文信息与已归档成果记录不一致，需人工复核"
            if is_scored
            else "申报论文类型与已归档成果记录冲突"
        )

    if (
        fact.affiliation is not None
        and declared_affiliation not in ("", "unknown")
        and declared_affiliation != fact.affiliation
    ):
        reasons.append(
            "预评分论文信息与已归档成果记录不一致，需人工复核"
            if is_scored
            else "申报论文第一作者单位与已归档成果记录冲突"
        )


def _snapshot_from_version(version: object) -> Mapping[str, object]:
    if version is None:
        return {}
    if isinstance(version, Mapping):
        mapping = _as_mapping(cast(object, version))
        nested = _as_mapping(mapping.get("snapshot"))
        if nested:
            return nested
        if "requirements" in mapping or "form" in mapping:
            return mapping
        return {}
    return _as_mapping(getattr(version, "snapshot", None))


def archive_review_reasons(
    version: object,
    suggestion: object = None,
) -> list[str]:
    """Audit scholarship declarations and frozen scoring against archived references."""
    snapshot = _snapshot_from_version(version)
    if not snapshot:
        return []
    requirements = _as_mapping(snapshot.get("requirements"))
    if requirements.get("kind") != "scholarship":
        return []

    raw_refs = [_as_mapping(r) for r in _as_list(snapshot.get("references"))]
    refs = [r for r in raw_refs if r]
    if not refs:
        return []

    allowed_kinds = allowed_reference_kinds(requirements)
    paper_facts, comp_facts, _ = collect_archived_facts(refs, allowed_kinds)
    if not paper_facts and not comp_facts:
        return []

    reasons: list[str] = []
    raw_form = _as_mapping(snapshot.get("form"))
    scoring_form = _as_mapping(snapshot.get("scoring_form"))
    suggestion_map = _as_mapping(suggestion)

    for comp in _as_list(raw_form.get("competitions")):
        item = _as_mapping(comp)
        key = normalized_key(_text(item.get("name")))
        fact = comp_facts.get(key)
        if fact is not None:
            _audit_competition_item(item, fact, is_scored=False, reasons=reasons)

    for source_map in (scoring_form, suggestion_map):
        for comp in _as_list(source_map.get("competitions")):
            item = _as_mapping(comp)
            key = normalized_key(_text(item.get("name")))
            fact = comp_facts.get(key)
            if fact is not None:
                _audit_competition_item(item, fact, is_scored=True, reasons=reasons)

    for paper in _as_list(raw_form.get("papers")):
        item = _as_mapping(paper)
        key = normalized_key(_text(item.get("title")))
        fact = paper_facts.get(key)
        if fact is not None:
            _audit_paper_item(item, fact, is_scored=False, reasons=reasons)

    for source_map in (scoring_form, suggestion_map):
        for paper in _as_list(source_map.get("papers")):
            item = _as_mapping(paper)
            key = normalized_key(_text(item.get("title")))
            fact = paper_facts.get(key)
            if fact is not None:
                _audit_paper_item(item, fact, is_scored=True, reasons=reasons)

    return list(dict.fromkeys(reasons))
