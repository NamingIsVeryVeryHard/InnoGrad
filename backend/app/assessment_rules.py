"""Versioned scholarship pre-scoring and midterm forms; never an admission decision.

Adapted from doctoral-annual-review/src/lib/scholarship-scoring.ts (v8).
Numbers are deterministic; subjective keyword matches are explicitly provisional.
Student declarations must never be presented as publisher verification.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import math
import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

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


def requirements(kind):
    if kind == "midterm":
        from .annual_assessment import annual_requirements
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


def clean(v):
    return "" if str(v).strip() in ("", "无", "暂无", "未填写", "不涉及", "0", "-") else str(v).strip()


def match(pattern, text):
    return bool(re.search(pattern, text, re.I))


def tiers(text, choices, fallback):
    return next((score for pattern, score in choices if match(pattern, text)), fallback)


def normalized_title(title):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", title).casefold())


def score_scholarship(form):
    form = ScholarshipForm.model_validate(form).model_dump()
    scores = {key: 0 for key in SCORE_FIELDS}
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
    research, service = clean(form["research_application"]), clean(form["student_service"])
    if research:
        concrete = match("系统|模型|算法|工具|数据集|问卷|论文|报告|研究|评测|评估|实验|会议|成果|开源|下载", research)
        scores["strategy"] = tiers(research, [("国家战略|学校战略|国家智慧教育|教育部|国家级教育|研究院重点", 12), ("智能教育|教育大模型|教育智能体|智能测评|智慧教育|教育数据|教育场景|教学|课程|教师|学生|课堂|学情", 10), ("大模型|智能体|人工智能|机器学习|多模态|评测|评估|数据智能", 8)], 5 if concrete else 3)
        scores["contribution"] = tiers(research, [("主持|负责人|牵头|独立完成|带领团队|核心贡献", 12), ("深度参与|主要负责|承担|负责|核心成员", 9), ("参与|协助|建设|研发|开发", 6)], 3 if concrete else 2)
        scores["importance"] = tiers(research, [("国家智慧教育|国家级平台|国家战略|教育部|上线实际业务", 10), ("省部级|学校战略|研究院重点|公共服务平台|头部企业|字节跳动|腾讯|华为", 8), ("校级|研究院|学院|平台|系统|基地|基金", 6), ("国际会议|全国.*会议|优秀报告奖|成果入选", 5)], 4 if concrete else 2)
        scores["completion"] = tiers(research, [("已上线|正式上线|落地|实际业务|开放使用|采用|应用于|结项|结题|完成|发布|开源", 6), ("获奖|入选|录用|接收|展示|下载|形成|构建|报告|问卷|数据集|原型", 5), ("研发|开发|论文|算法|系统|模型|实验|投稿", 4), ("在研|正在|拟|计划|可为|支撑|应用潜力", 2)], 1)
        scores["application"] = tiers(research, [("国家智慧教育|国家级平台|上线实际业务|大规模应用|服务.*(?:万|千).*人", 8), ("正式上线|开放使用|实际业务|企业采用|落地|推广应用|公共服务平台", 6), ("平台|系统|原型|实证|试点|数据集|开源", 4), ("应用|支撑|价值|影响|可为|提供方法", 2)], 1)
    for item in re.split(r"\n+|；|;", service):
        if not item:
            continue
        scores["student_work"] += tiers(item, [("主席|(?:党支部|团委|学生会)书记(?!助理)|主要负责人|主任", 4), ("班长|团支书|副书记|书记助理", 3), ("部长|助理|核心干部|秘书", 2), ("委员|宣传工作|楼层长|组长", 1.5), ("研究生会|党支部|班级|学生工作", 1)], 0)
        scores["social_service"] += tiers(item, [("志愿|公益|社会实践|服务|培训|科普|支教", 1), ("审稿|程序委员|学术年会|会务|组织活动|主持.*报告", .5)], 0)
    for key in ("strategy", "contribution", "importance", "completion", "application"):
        reasons[key] = "仅根据科研应用原文关键词生成预评分，需教师结合实际贡献核定。" if research else "科研应用栏未填写，计0分。"
    for key in ("student_work", "social_service"):
        reasons[key] = "仅根据学生工作及社会服务栏计算，需教师复核投入与角色。" if service else "学生工作及社会服务栏未填写，计0分。"
    scores = {k: rounded(min(SCORE_FIELDS[k][1], v)) for k, v in scores.items()}
    warnings.insert(0, "本结果是规则预评分，不是大模型评分或正式评选结果；未执行论文官网检索。")
    return {"rule_version": RULE_VERSION, "source": "rules", "scores": scores,
            "reasons": reasons, "papers": papers, "competitions": contests,
            "warnings": warnings, **totals(scores)}


def totals(scores):
    groups = {
        "research_competition": rounded(sum(scores[k] for k in ("papers", "patents", "competitions"))),
        "organized_research": rounded(sum(scores[k] for k in ("strategy", "contribution", "importance", "completion"))),
        "student_service": rounded(sum(scores[k] for k in ("student_work", "social_service", "application"))),
    }
    return {"groups": groups, "total": rounded(sum(groups.values()))}


def preview(kind, form, rules):
    if kind == "scholarship":
        return score_scholarship(form)
    from .annual_assessment import DIMENSIONS
    return {"rule_version": rules["version"], "source": "pending", "total": None,
            "dimensions": [{"name": name, "information": None, "target": None, "score": None,
                            "weight": rules["weights"][name], "basis": "尚未完成语义审核"}
                           for name in DIMENSIONS],
            "warnings": ["等待模型提取年度报告事实或教师分项评分；未调用模型时不伪造审核分数。"]}


def final_result(kind, body, rules):
    from .annual_assessment import DIMENSIONS, js_round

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
    dimensions = []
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
