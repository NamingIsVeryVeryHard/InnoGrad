"""Versioned scholarship pre-scoring and midterm forms; never an admission decision.

Adapted from doctoral-annual-review/src/lib/scholarship-scoring.ts (v8).
Numbers are deterministic; subjective keyword matches are explicitly provisional.
Student declarations must never be presented as publisher verification.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Any, Literal, TypedDict

if TYPE_CHECKING:
    from .batch import ConfirmInput

from pydantic import BaseModel, ConfigDict, Field

from .archive_verify import (
    allowed_reference_kinds,
    archived_patent_counts,
    collect_archived_facts,
    normalized_key,
)

ASSESSMENT_KINDS = frozenset({"scholarship", "midterm"})
RULE_VERSION = "scholarship-40-40-20-v1"
SCORE_FIELDS = {
    "papers": ("论文", 28), "patents": ("专利与软著", 6),
    "competitions": ("竞赛", 6), "strategy": ("科研方向契合", 12),
    "contribution": ("科研个人贡献", 12), "importance": ("项目重要性", 10),
    "completion": ("完成与产出", 6), "student_work": ("学生工作", 8),
    "social_service": ("社会服务", 4), "application": ("科研应用价值", 8),
}
BASES = {"Nature/Science/Cell": 24, "Nature子刊": 18,
         "CCF-A": 12, "SCI/SSCI一区": 10, "CCF-B": 8,
         "SCI/SSCI二区": 7, "CCF-C": 5, "SCI/SSCI三区": 4,
         "其他SCI/EI/核心": 3, "其他正式论文": 2}
ROLES = {"first": 1, "advisor_first": 1, "corresponding": .9,
         "co_corresponding": .6, "second": .5, "third": .3, "other": .15}


class StrictForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class Paper(StrictForm):
    title: str = Field(min_length=1, max_length=500)
    venue: str = Field(default="", max_length=300)
    grade: Literal["Nature/Science/Cell", "Nature子刊",
                   "CCF-A", "SCI/SSCI一区", "CCF-B", "SCI/SSCI二区", "CCF-C",
                   "SCI/SSCI三区", "其他SCI/EI/核心", "其他正式论文"]
    status: Literal["published", "accepted", "submitted", "revision", "preprint", "unknown"]
    paper_type: Literal["long", "short", "findings"] = "long"
    role: Literal["first", "advisor_first", "cofirst", "corresponding", "co_corresponding",
                  "second", "third", "other"]
    cofirst_count: int = Field(default=2, ge=2, le=30, strict=True)
    first_author_affiliation: str = Field(default="", max_length=800)
    affiliation: Literal["ecnu", "other", "unknown"] = "unknown"
    source_url: str = Field(default="", max_length=2000)


class Competition(StrictForm):
    name: str = Field(min_length=1, max_length=500)
    level: Literal["national", "provincial", "school", "institute", "unknown"]
    award: Literal["first", "second", "third", "other", "unknown"]
    role: Literal["individual", "leader", "core", "member", "unknown"]
    team_size: int | None = Field(default=None, ge=1, le=1000, strict=True)


class ScholarshipForm(StrictForm):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=10000)
    papers: list[Paper] = Field(default_factory=list, max_length=50)
    patent_preliminary: int = Field(default=0, ge=0, le=1000, strict=True)
    patent_application_only: int = Field(default=0, ge=0, le=1000, strict=True)
    software_count: int = Field(default=0, ge=0, le=1000, strict=True)
    competitions: list[Competition] = Field(default_factory=list, max_length=50)
    research_application: str = Field(default="", max_length=15000)
    student_service: str = Field(default="", max_length=15000)


class MidtermForm(StrictForm):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=15000)
    grade_stage: str = Field(default="", max_length=200)
    plan: str = Field(min_length=1, max_length=10000)


def requirements(kind: str) -> dict[str, Any]:
    if kind == "midterm":
        from .annual import annual_requirements
        return annual_requirements()
    if kind != "scholarship":
        raise ValueError("不支持的评审类别")
    return {
        "kind": kind, "version": RULE_VERSION,
        "required_fields": ["title", "summary"],
        "attachment_required": True, "review_policy": "assessment_manual",
        "instructions": ("核对论文状态、署名及单位、专利状态、竞赛贡献，分别核对科研应用和社会工作；"
                         "提供原文依据与修改建议，不作自动获奖决定。"),
    }


BUILTIN_RULES = [
    {"id": "scholarship-1", "title": "奖学金评审（40/40/20）", "date": "",
     "content": "旧项目规则预评分，必须由教师核定；不自动认定获奖。",
     "requirements": requirements("scholarship")},
    {"id": "midterm-1", "title": "中期考核（年度报告八项指标）", "date": "",
     "content": "复用年度报告量表2026.9：信息40+目标60，加权总分；教师核定结论。",
     "requirements": requirements("midterm")},
]


def validate_form(kind, form, file_ids, _task_requirements=None):
    model = ScholarshipForm if kind == "scholarship" else MidtermForm
    value = model.model_validate(form).model_dump()
    if not file_ids:
        raise ValueError("请上传申报表或中期考核报告附件")
    return value


def rounded(v):
    return float(Decimal(str(v)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def clean(v: object) -> str:
    return "" if str(v).strip() in ("", "无", "暂无", "未填写", "不涉及", "0", "-") else str(v).strip()


def match(pattern: str, text: str) -> bool:
    return bool(re.search(pattern, text, re.IGNORECASE))


def tiers(text, choices, fallback):
    return next((score for pattern, score in choices if match(pattern, text)), fallback)


def normalized_title(title: str) -> str:
    return normalized_key(title)


_NON_ACTUAL = re.compile(
    r"(?<!研发)计划|打算|准备(?:于|在|将|开展|完成)|预计|拟(?:于|在|将|开展|完成|参与|开发|接入|上线|推广)|"
    r"下一步|下一阶段|未来将|将于|尚未|并未|未曾|未能|未(?:参与|负责|完成|上线|正式|结题|结项|应用|试点|试用|开展|涉及|对接|用于|面向)|"
    r"暂无|没有|并非|不是|无关|不(?:涉及|属于|面向|聚焦|适用)|^无(?:科研|项目|成果)|"
    r"\b(?:planned|planning|plans? to|not yet|no research)\b", re.IGNORECASE,
)


def factual_clauses(text: str) -> list[str]:
    """Keep affirmative clauses for keyword matching, preserving the original for citations."""
    return [
        clause for part in re.split(r"[，,。；;！？\n]", text)
        if (clause := part.strip()) and not _NON_ACTUAL.search(clause)
    ]


_STUDENT_WORK_ROLES: tuple[tuple[str, re.Pattern[str], float], ...] = (
    ("主席", re.compile(r"主席"), 4.0),
    ("党支部书记", re.compile(r"党支部书记(?!助理)"), 4.0),
    ("团委书记", re.compile(r"团委书记(?!助理)"), 4.0),
    ("学生会书记", re.compile(r"学生会书记(?!助理)"), 4.0),
    ("主要负责人", re.compile(r"主要负责人"), 4.0),
    ("主任", re.compile(r"主任"), 4.0),
    ("班长", re.compile(r"班长"), 3.0),
    ("团支书", re.compile(r"团支书"), 3.0),
    ("副书记", re.compile(r"副书记"), 3.0),
    ("书记助理", re.compile(r"书记助理"), 3.0),
    ("部长", re.compile(r"部长"), 2.0),
    ("助理", re.compile(r"(?<!书记)助理"), 2.0),
    ("核心干部", re.compile(r"核心干部"), 2.0),
    ("秘书", re.compile(r"秘书"), 2.0),
    ("委员", re.compile(r"委员"), 1.5),
    ("宣传工作", re.compile(r"宣传工作"), 1.5),
    ("楼层长", re.compile(r"楼层长"), 1.5),
    ("组长", re.compile(r"组长"), 1.5),
    ("研究生会", re.compile(r"研究生会"), 1.0),
    ("党支部", re.compile(r"党支部"), 1.0),
    ("班级", re.compile(r"班级"), 1.0),
    ("学生工作", re.compile(r"学生工作"), 1.0),
)
_WORK_ROLE_TOKENS = (
    r"主席|(?:党支部|团委|学生会)书记(?!助理)|主要负责人|主任|"
    r"班长|团支书|副书记|书记助理|部长|助理|核心干部|秘书|"
    r"委员|宣传工作|楼层长|组长|研究生会|党支部|班级|学生工作|职务|干部"
)
_NEGATED_WORK_RE = re.compile(
    rf"(?:(?:未|没有|没|非|并非|无|暂无|从未|并未)(?:曾)?(?:担任|任|做过|当过|参加|参与|从事|负责|是)?|不(?:担任|任|是|参加|参与|从事|负责))(?:过)?(?:任何)?(?:[\u4e00-\u9fff]{{0,4}})?(?:{_WORK_ROLE_TOKENS})"
)
_PLANNED_WORK_RE = re.compile(
    rf"(?:计划|拟|打算|准备|希望|预计|将要|拟于)(?:竞选|担任|任|参加|参与|从事|加入)(?:[\u4e00-\u9fff]{{0,6}})?(?:{_WORK_ROLE_TOKENS})"
)
_ASSISTING_WORK_RE = re.compile(
    rf"(?:协助|配合|辅助|帮助|协同|跟随|听从|在)(?:[\u4e00-\u9fff]{{0,4}})?(?:{_WORK_ROLE_TOKENS})"
)

_SOCIAL_SERVICE_TIERS: tuple[tuple[re.Pattern[str], float], ...] = (
    (re.compile(r"志愿|公益|社会实践|服务|培训|科普|支教"), 1.0),
    (re.compile(r"审稿|程序委员|学术年会|会务|组织活动|主持.*报告"), 0.5),
)
_SOCIAL_TOKENS = (
    r"志愿|公益|社会实践|服务|培训|科普|支教|审稿|程序委员|学术年会|会务|组织活动"
)
_NEGATED_SOCIAL_RE = re.compile(
    rf"(?:(?:未|没有|没|无|暂无|从未|并未)(?:曾)?(?:参加|参与|从事|开展|组织|承担)?|不(?:参加|参与|从事))(?:过)?(?:任何)?(?:[\u4e00-\u9fff]{{0,4}})?(?:{_SOCIAL_TOKENS})"
)
_PLANNED_SOCIAL_RE = re.compile(
    rf"(?:计划|拟|打算|准备|希望|预计|将要|拟于)(?:参加|参与|从事|开展|组织|承担)(?:[\u4e00-\u9fff]{{0,6}})?(?:{_SOCIAL_TOKENS})"
)


def _score_student_work(service: str) -> float:
    total = 0.0
    seen_roles: set[str] = set()
    for item in re.split(r"\n+|；|;", service):
        if not item.strip():
            continue
        best: tuple[str, float] | None = None
        for clause in re.split(r"[，,、。]+", item):
            text = clause.strip()
            if not text:
                continue
            if (
                _NEGATED_WORK_RE.search(text)
                or _PLANNED_WORK_RE.search(text)
                or _ASSISTING_WORK_RE.search(text)
            ):
                continue
            for role_key, pattern, points in _STUDENT_WORK_ROLES:
                if pattern.search(text):
                    if best is None or points > best[1]:
                        best = (role_key, points)
                    break
        if best is not None and best[0] not in seen_roles:
            seen_roles.add(best[0])
            total += best[1]
    return total


def _score_social_service(service: str) -> float:
    total = 0.0
    for item in re.split(r"\n+|；|;", service):
        if not item.strip():
            continue
        best = 0.0
        for clause in re.split(r"[，,、。]+", item):
            text = clause.strip()
            if not text:
                continue
            if _NEGATED_SOCIAL_RE.search(text) or _PLANNED_SOCIAL_RE.search(text):
                continue
            for pattern, points in _SOCIAL_SERVICE_TIERS:
                if pattern.search(text):
                    best = max(best, points)
                    break
        total += best
    return total


def eligible_scholarship_form(
    form: Mapping[str, object],
    refs: Sequence[Mapping[str, object]] | None,
    requirements: Mapping[str, object] | None,
) -> dict[str, object]:
    """Filter a scholarship form to archived references allowed by explicit batch rules."""
    validated = ScholarshipForm.model_validate(form)
    allowed_kinds = allowed_reference_kinds(requirements)
    if allowed_kinds is None:
        return validated.model_dump()

    paper_facts, comp_facts, software_regs = collect_archived_facts(refs, allowed_kinds)
    preliminary, applied = archived_patent_counts(refs, allowed_kinds)

    papers: list[Paper] = []
    seen_papers: set[str] = set()
    seen_dois: set[str] = set()
    for paper in validated.papers:
        key = normalized_title(paper.title)
        fact = paper_facts.get(key)
        if fact is None or key in seen_papers or fact.dois & seen_dois:
            continue
        seen_papers.add(key)
        seen_dois.update(fact.dois)
        updates: dict[str, object] = {
            "status": fact.status if fact.status is not None else "unknown"
        }
        if fact.grade is not None:
            updates["grade"] = fact.grade
        if fact.role is not None and not (
            fact.role == "corresponding" and paper.role == "co_corresponding"
        ):
            updates["role"] = fact.role
        effective_role = updates.get("role", paper.role)
        if (
            effective_role == "cofirst"
            and fact.author_order is not None
            and fact.author_order > paper.cofirst_count
        ):
            updates["cofirst_count"] = min(30, fact.author_order)
        if fact.paper_type is not None:
            updates["paper_type"] = fact.paper_type
        if fact.affiliation is not None:
            updates["affiliation"] = fact.affiliation
        if not paper.venue and fact.venue:
            updates["venue"] = fact.venue
        papers.append(paper.model_copy(update=updates))

    competitions: list[Competition] = []
    seen_comps: set[str] = set()
    for comp in validated.competitions:
        key = normalized_title(comp.name)
        fact = comp_facts.get(key)
        if fact is None or key in seen_comps:
            continue
        seen_comps.add(key)
        updates = {
            "level": fact.level if fact.level is not None else "unknown",
            "award": fact.award if fact.award is not None else "unknown",
            "role": fact.role if fact.role is not None else "unknown",
        }
        if fact.team_size is not None:
            updates["team_size"] = min(1000, fact.team_size)
        competitions.append(comp.model_copy(update=updates))

    return validated.model_copy(
        update={
            "papers": papers,
            "competitions": competitions,
            "software_count": min(1000, len(software_regs)),
            "patent_preliminary": preliminary,
            "patent_application_only": applied,
        }
    ).model_dump()


def score_scholarship(form: object) -> dict[str, Any]:
    form = ScholarshipForm.model_validate(form).model_dump()
    scores: dict[str, float] = {key: 0.0 for key in SCORE_FIELDS}
    reasons, papers, contests, warnings, seen = {}, [], [], [], set()
    for p in form["papers"]:
        key = normalized_title(p["title"])
        duplicate = key in seen
        seen.add(key)
        base = BASES[p["grade"]]
        if p["paper_type"] == "findings":
            base = 18 if base >= 24 else 12 if base >= 18 else 8 if base >= 12 else 5 if base >= 8 else 3 if base >= 5 else min(base, 2)
        status = 1 if p["status"] in ("published", "accepted") else 0
        author = ROLES.get(p["role"], .75 if p["cofirst_count"] == 2 else .6 if p["cofirst_count"] == 3 else .45)
        short = .6 if p["paper_type"] == "short" else 1
        affiliation = 0 if p["affiliation"] == "other" else 1
        score = 0 if duplicate else rounded(base * status * author * short * affiliation)
        reason = f"基础{base} × 状态{status} × 类型{short} × 署名{author} × 单位{affiliation}"
        if duplicate:
            reason = "标题归一化后重复，本项不再计分"
        if p["affiliation"] == "unknown":
            warnings.append(f"《{p['title']}》第一作者单位未明确：暂计申报预评分，教师需核定")
        if p["status"] == "unknown":
            warnings.append(f"《{p['title']}》发表状态未明确：暂不计分，教师需核定")
        papers.append({**p, "score": score, "reason": reason, "verification": "学生申报，尚非官网核验"})
    scores["papers"] = min(28, rounded(sum(p["score"] for p in papers)))
    scores["patents"] = min(6, form["patent_preliminary"] * 2 + form["patent_application_only"] + min(2, form["software_count"]))
    reasons["papers"] = "逐篇计算，累计封顶28；共同一作2人0.75、3人0.6、4人及以上0.45。"
    reasons["patents"] = f"初审通过{form['patent_preliminary']}×2 + 仅申请{form['patent_application_only']}×1 + 软著min({form['software_count']},2)，封顶6；同一专利不得填两栏。"
    seen = set()
    for c in form["competitions"]:
        key = normalized_title(c["name"])
        level = {"national": 1, "provincial": .7, "school": .35, "institute": .2, "unknown": .25}[c["level"]]
        if "蓝桥杯" in c["name"]:
            level = .35 if c["level"] == "provincial" else .7 if c["level"] == "national" else level
        base = {"first": 6, "second": 5, "third": 4, "other": 1.5, "unknown": .5}[c["award"]]
        if c["award"] == "unknown":
            level = 1
        contribution = 1 if c["role"] in ("individual", "leader") else .8 if c["role"] == "core" else 1 / c["team_size"] if c["team_size"] else .5
        score = 0 if key in seen else rounded(base * level * contribution)
        reason = "重复竞赛，不再计分" if key in seen else f"等级{base} × 层次{level} × 贡献{rounded(contribution)}"
        seen.add(key)
        contests.append({**c, "score": score, "reason": reason})
    scores["competitions"] = min(6, rounded(sum(c["score"] for c in contests)))
    reasons["competitions"] = "逐项计分后封顶6；团队人数不明按0.5；个人赛与第一负责人/队长不按人数折减。"
    research_claims = clean(form["research_application"])
    service = clean(form["student_service"])
    research = "；".join(factual_clauses(research_claims))
    if research:
        concrete = match("系统|模型|算法|工具|数据集|问卷|论文|报告|研究|评测|评估|实验|会议|成果|开源|下载", research)
        scores["strategy"] = tiers(research, [("国家战略|学校战略|国家智慧教育|教育部|国家级教育|研究院重点", 12), ("智能教育|教育大模型|教育智能体|智能测评|智慧教育|教育数据|教育场景|教学|课程|教师|学生|课堂|学情", 10), ("大模型|智能体|人工智能|机器学习|多模态|评测|评估|数据智能", 8)], 5 if concrete else 3)
        scores["contribution"] = tiers(research, [("主持|负责人|牵头|独立完成|带领团队|核心贡献", 12), ("深度参与|主要负责|承担|负责|核心成员", 9), ("参与|协助|建设|研发|开发", 6)], 3 if concrete else 2)
        scores["importance"] = tiers(research, [("国家智慧教育|国家级平台|国家战略|教育部|上线实际业务", 10), ("省部级|学校战略|研究院重点|公共服务平台|头部企业|字节跳动|腾讯|华为", 8), ("校级|研究院|学院|平台|系统|基地|基金", 6), ("国际会议|全国.*会议|优秀报告奖|成果入选", 5)], 4 if concrete else 2)
        scores["completion"] = tiers(research, [("已上线|正式上线|落地|实际业务|开放使用|采用|应用于|结项|结题|完成|发布|开源", 6), ("获奖|入选|录用|接收|展示|下载|形成|构建|报告|问卷|数据集|原型", 5), ("研发|开发|论文|算法|系统|模型|实验|投稿", 4), ("在研|正在|拟|计划|可为|支撑|应用潜力", 2)], 1)
        scores["application"] = tiers(research, [("国家智慧教育|国家级平台|上线实际业务|大规模应用|服务.*(?:万|千).*人", 8), ("正式上线|开放使用|实际业务|企业采用|落地|推广应用|公共服务平台", 6), ("平台|系统|原型|实证|试点|数据集|开源", 4), ("应用|支撑|价值|影响|可为|提供方法", 2)], 1)
    if service:
        scores["student_work"] = _score_student_work(service)
        scores["social_service"] = _score_social_service(service)
    for key in ("strategy", "contribution", "importance", "completion", "application"):
        reasons[key] = "仅根据科研应用原文关键词生成预评分，需教师结合实际贡献核定。" if research else "科研应用栏缺少可核对的实绩，计0分。"
    reasons["student_work"] = (
        "按学生自报计分（同职务不重复计分，封顶8分）。"
        if service
        else "学生工作及社会服务栏未填写，计0分。"
    )
    reasons["social_service"] = (
        "按学生自报计分（封顶4分）。"
        if service
        else "学生工作及社会服务栏未填写，计0分。"
    )
    scores = {k: rounded(min(SCORE_FIELDS[k][1], v)) for k, v in scores.items()}
    evidence: list[dict[str, str]] = []
    if research and any(
        scores[k] > 0
        for k in ("strategy", "contribution", "importance", "completion", "application")
    ):
        evidence.append(
            {
                "label": "科研应用价值",
                "quote": research_claims[:1000],
                "source": "表单·科研应用价值",
            }
        )
    if service and any(scores[k] > 0 for k in ("student_work", "social_service")):
        evidence.append(
            {
                "label": "学生工作与社会服务",
                "quote": service[:1000],
                "source": "表单·学生工作与社会服务",
            }
        )
    warnings.insert(0, "本结果是规则预评分，不是大模型评分或正式评选结果；未执行论文官网检索。")
    return {"rule_version": RULE_VERSION, "source": "rules", "scores": scores,
            "reasons": reasons, "papers": papers, "competitions": contests,
            "evidence": evidence, "warnings": warnings, **totals(scores)}


class ScoreTotals(TypedDict):
    groups: dict[str, float]
    total: float


def totals(scores: Mapping[str, float]) -> ScoreTotals:
    groups = {
        "research_competition": rounded(sum(scores[k] for k in ("papers", "patents", "competitions"))),
        "organized_research": rounded(sum(scores[k] for k in ("strategy", "contribution", "importance", "completion"))),
        "student_service": rounded(sum(scores[k] for k in ("student_work", "social_service", "application"))),
    }
    return {"groups": groups, "total": rounded(sum(groups.values()))}


def preview(kind: str, form: object, rules: Mapping[str, Any]) -> dict[str, Any]:
    if kind == "scholarship":
        return score_scholarship(form)
    from .annual import DIMENSIONS
    return {"rule_version": rules["version"], "source": "pending", "total": None,
            "dimensions": [{"name": name, "information": None, "target": None, "score": None,
                            "weight": rules["weights"][name], "basis": "尚未完成语义审核"}
                           for name in DIMENSIONS],
            "warnings": ["等待模型提取年度报告事实或教师分项评分；未调用模型时不伪造审核分数。"]}


def final_result(kind: str, body: ConfirmInput, rules: Mapping[str, Any]) -> dict[str, Any]:
    from .annual import DIMENSIONS, js_round

    if kind == "scholarship":
        if set(body.scores) != set(SCORE_FIELDS) or body.dimensions:
            raise ValueError("奖学金必须逐项填写全部10个小分")
        for key, value in body.scores.items():
            if not math.isfinite(value) or not 0 <= value <= SCORE_FIELDS[key][1]:
                raise ValueError(f"{SCORE_FIELDS[key][0]}分数超出范围")
        scores = {key: rounded(value) for key, value in body.scores.items()}
        return {"source": "teacher", "rule_version": rules["version"], "scores": scores, **totals(scores)}
    if body.scores or len(body.dimensions) != 8 or {d.name for d in body.dimensions} != set(DIMENSIONS):
        raise ValueError("中期考核必须填写年度报告的八项指标")
    by_name = {d.name: d for d in body.dimensions}
    dimensions: list[dict[str, Any]] = []
    for name in DIMENSIONS:
        d = by_name[name]
        cap = 49 if d.information <= 9 else 100
        if name == "课程学习" and rules["targets"]["required_credits"] is None:
            cap = min(cap, 79)
        if d.target_status == "未达标" and name == "课程学习":
            cap = min(cap, 59)
        score = rounded(min(cap, d.information + d.target))
        dimensions.append({**d.model_dump(), "score": score, "cap": cap, "weight": rules["weights"][name]})
    total = js_round(sum(d["score"] * d["weight"] / 100 for d in dimensions))
    return {"source": "teacher", "rule_version": rules["version"], "dimensions": dimensions,
            "total": total, "suggested_conclusion": "合格" if total >= 60 else "不合格"}
