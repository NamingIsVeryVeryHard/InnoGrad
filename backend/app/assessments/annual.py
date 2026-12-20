"""Annual-report rubric 2026.9 reused by midterm assessment, not a new rubric."""

import re
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

DIMENSIONS = [
    "年级与年度目标",
    "课程学习",
    "文献阅读",
    "科研训练",
    "课题进展与个人贡献",
    "智能教育契合度",
    "学术交流",
    "实践落地",
]
PROFILES = {
    "balanced": [10, 12, 12, 16, 16, 12, 10, 12],
    "evidence-strict": [8, 12, 12, 20, 18, 12, 8, 10],
    "early-stage": [16, 20, 18, 14, 10, 10, 8, 4],
    "graduation-stage": [6, 6, 8, 18, 20, 12, 10, 20],
}
PROFILE_NAMES = {
    "balanced": "综合平衡",
    "evidence-strict": "证据严格",
    "early-stage": "博一博二培养",
    "graduation-stage": "毕业阶段成果",
}
TARGET_POINTS = {
    "达标": 30,
    "部分达标": 20,
    "未达标": 5,
    "待核验": 20,
    "未体现": 5,
    "信息不足": 20,
}

DOCTORAL_YEAR = re.compile(
    r"^\s*(?:(?:培养阶段|年级|(?:\w+\s+)?evidence)\s*[:：]\s*|(?:本人|我)?(?:目前是?|现在是?|现为|现就读于|是|为)\s*)?"
    r"(?P<year>博士(?:研究生)?(?:第?[一二三四五六七八12345678]\s*(?:年级|级)|第[一二三四五六七八12345678]年)"
    r"|(?:doctoral|ph\.?d\.?)\s+year\s+(?:one|two|three|four|five|six|seven|eight|[1-8])\b)\s*$",
    re.IGNORECASE,
)
PLAN_PREFIX = re.compile(
    r"^\s*(?:(?:本人|我)?(?:本年度|研究|下一步|下一阶段|未来|后续)?(?:目标|计划|打算|准备)|"
    r"(?:本人|我)?拟(?:开展|完成|构建|参与|推进|发表|投稿|学习|担任)|"
    r"(?:(?:two|three|\d+)\s+)?goals?\b|(?:next\s+)?plans?\b)",
    re.IGNORECASE,
)
COVER = re.compile(
    r"^(?:(?:[\w -]+\s+)?cover(?:\s+page)?|封面|报告封面)$", re.IGNORECASE
)

_GRADE_FACT = re.compile(
    r"博士|博[一二三四五六七八1-8]|培养阶段|年级|入学|doctoral|ph\.?d\.?\s*year",
    re.IGNORECASE,
)
_GOAL_FACT = re.compile(
    r"目标|计划|规划|拟(?:开展|完成|构建|推进|发表|投稿)|预期|指标|任务|安排|goal|plan|objective|milestone",
    re.IGNORECASE,
)
_DIMENSION_FACT_PATTERNS: dict[str, re.Pattern[str]] = {
    "课程学习": re.compile(
        r"课程|学分|成绩|绩点|gpa|修读|修满|修完|选修|必修|公共课|专业课|学位课|培养方案|credit|course|transcript",
        re.IGNORECASE,
    ),
    "文献阅读": re.compile(
        r"文献|精读|泛读|阅读|研读|读书|综述|书目|笔记|literature|reading|bibliography",
        re.IGNORECASE,
    ),
    "科研训练": re.compile(
        r"科研|研究|实验|投稿|论文|期刊|会议|专利|软著|方法|训练|模型|算法|数据|评测|分析|撰写|录用|发表|在审|修回|课题|"
        r"research|experiment|submi|manuscript|paper|journal|conference",
        re.IGNORECASE,
    ),
    "课题进展与个人贡献": re.compile(
        r"课题|项目|研发|开发|实现|构建|设计|完成|搭建|优化|改进|验证|测试|主导|负责|承担|参与|贡献|代码|系统|框架|平台|"
        r"实验|模块|算法|原型|进展|成果|project|develop|implement|build|design|contribut|complet",
        re.IGNORECASE,
    ),
    "智能教育契合度": re.compile(
        r"智能教育|教育|教学|学习|学生|教师|课堂|评测|辅导|智适应|智慧教育|教育大模型|教育智能体|素养|育人|学科|校园|"
        r"aied|education|learning|teaching|student|pedagog",
        re.IGNORECASE,
    ),
    "学术交流": re.compile(
        r"学术|会议|论坛|研讨|报告|讲座|组会|讨论班|交流|访学|沙龙|海报|宣讲|参会|汇报|答辩|"
        r"poster|seminar|workshop|conference|symposium|colloquium|talk|presentation|exchange",
        re.IGNORECASE,
    ),
    "实践落地": re.compile(
        r"实践|落地|应用|试点|部署|上线|运行|试用|合作|学校|中小学|高校|企业|示范|推广|转化|服务|平台|系统|产品|用户|"
        r"场景|实证|一线|教学点|deployment|pilot|practice|application|production|industry",
        re.IGNORECASE,
    ),
}
_COMPLETION_DIMENSIONS = frozenset({"科研训练", "课题进展与个人贡献", "实践落地"})
_OVERUSE_MIN_DIMENSIONS = 3
_OVERUSE_CHARS_PER_DIMENSION = 15


def evidence_statements(quote: str) -> list[str]:
    return re.split(
        r"[。；;!?！？\n]|\.(?=\s|$)|[，,]\s*(?=(?:本人|我|团队)?已|I\s+(?:have|built|tested|completed)\b)",
        quote,
        flags=re.IGNORECASE,
    )


def only_planned_work(quotes: Sequence[str] | Any) -> bool:
    statements = [
        statement.strip()
        for quote in quotes
        for statement in evidence_statements(str(quote))
    ]
    statements = [
        statement
        for statement in statements
        if statement and not COVER.fullmatch(statement)
    ]
    return any(PLAN_PREFIX.match(statement) for statement in statements) and all(
        PLAN_PREFIX.match(statement) or DOCTORAL_YEAR.fullmatch(statement)
        for statement in statements
    )


def _norm_quote(quote: str) -> str:
    return re.sub(r"\s+", "", quote).strip()


def dimension_quotes_supported(
    name: str, fact: Mapping[str, Any], quotes: Sequence[str]
) -> bool:
    joined = "\n".join(q for q in quotes if q.strip())
    if not joined:
        return False
    if name == DIMENSIONS[0]:
        has_grade = bool(_GRADE_FACT.search(joined))
        has_goal = bool(_GOAL_FACT.search(joined))
        if fact.get("grade_known") and not has_grade:
            return False
        if (fact.get("goal_count") or 0) > 0 and not has_goal:
            return False
        return has_grade or has_goal
    pattern = _DIMENSION_FACT_PATTERNS.get(name)
    if pattern is None:
        return True
    return bool(pattern.search(joined))


def audit_annual_evidence(facts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Audit per-dimension claim-to-quote grounding and cross-dimension citation reuse."""
    unsupported: list[str] = []
    planned_only: list[str] = []
    quote_dims: dict[str, list[str]] = {}
    for fact in facts:
        name = fact.get("name")
        if not isinstance(name, str) or (
            name not in _DIMENSION_FACT_PATTERNS and name != DIMENSIONS[0]
        ):
            continue
        status = fact.get("target_status")
        positive = bool(
            fact.get("claim_present")
            or fact.get("observed_present")
            or fact.get("grade_known")
            or (fact.get("goal_count") or 0) > 0
            or (fact.get("action_count") or 0) > 0
            or status in ("达标", "部分达标")
        )
        if not positive:
            continue
        raw_ev = fact.get("evidence")
        ev_items: Sequence[Any] = (
            cast(Sequence[Any], raw_ev)
            if isinstance(raw_ev, Sequence) and not isinstance(raw_ev, (str, bytes))
            else ()
        )
        quotes: list[str] = []
        for item in ev_items:
            if isinstance(item, Mapping):
                raw_quote = cast(Mapping[str, Any], item).get("quote")
                if isinstance(raw_quote, str) and raw_quote.strip():
                    quotes.append(raw_quote)
        if not quotes:
            continue
        if not dimension_quotes_supported(name, fact, quotes):
            unsupported.append(name)
        elif (
            name in _COMPLETION_DIMENSIONS
            and only_planned_work(quotes)
            and (
                fact.get("observed_present")
                or (fact.get("action_count") or 0) > 0
                or status in ("达标", "部分达标")
            )
        ):
            planned_only.append(name)
        seen_for_dim: set[str] = set()
        for quote in quotes:
            key = _norm_quote(quote)
            if not key or key in seen_for_dim:
                continue
            seen_for_dim.add(key)
            quote_dims.setdefault(key, []).append(name)
    unsupported_set = set(unsupported)
    overused: list[dict[str, Any]] = []
    for key, dims in quote_dims.items():
        if len(dims) < _OVERUSE_MIN_DIMENSIONS:
            continue
        if any(d in unsupported_set for d in dims) or len(
            key
        ) < _OVERUSE_CHARS_PER_DIMENSION * len(dims):
            overused.append({"dimensions": dims, "length": len(key)})
    return {
        "unsupported_dimensions": unsupported,
        "planned_only_dimensions": planned_only,
        "overused_quotes": overused,
    }


def js_round(value: float | Decimal | str) -> int:
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def annual_requirements(
    profile: str = "balanced",
    required_credits: float | None = None,
) -> dict[str, Any]:
    return {
        "kind": "midterm",
        "version": "annual-rubric-2026.9-midterm-v1",
        "required_fields": ["title", "summary", "plan"],
        "attachment_required": True,
        "review_policy": "assessment_manual",
        "profile": profile,
        "weights": dict(zip(DIMENSIONS, PROFILES[profile])),
        "targets": {
            "required_credits": required_credits,
            "literature": 50,
            "submissions": 1,
            "submission_hard": False,
            "academic_events": None,
        },
        "instructions": "中期考核沿用年度报告八项指标。信息完整度40分、目标达成度60分；"
        "不设证据强度或具体性分。核对年级目标、课程、阅读、科研、贡献、智能教育、交流、落地。"
        "文献50篇/学年及高水平投稿1次/学年是建议，不是单独否决条件。"
        "未配置学分不得虚构培养标准。AI写作仅提示风险，不确定性判定、不计入八项得分。",
    }


def score_annual(
    facts: Sequence[Mapping[str, Any]], rules: Mapping[str, Any]
) -> dict[str, Any]:
    """Facts classified by model/teacher; scores computed locally as in legacy rubric."""
    if {str(x["name"]) for x in facts} != set(DIMENSIONS) or len(facts) != 8:
        raise ValueError("必须包含且仅包含年度报告八项指标")
    result: list[dict[str, Any]] = []
    by_name: dict[str, Mapping[str, Any]] = {str(f["name"]): f for f in facts}
    targets: Mapping[str, Any] = rules["targets"]
    weights: Mapping[str, Any] = rules["weights"]
    for name in DIMENSIONS:
        f = by_name[name]
        claim, observed = bool(f["claim_present"]), bool(f["observed_present"])
        if name == DIMENSIONS[0]:
            goals = int(f["goal_count"])
            grade = bool(f["grade_known"])
            info = (
                (35 if goals >= 2 else 29 if goals == 1 else 20)
                if grade
                else 18
                if goals
                else 8
            )
            target = 30 if goals >= 2 else 22 if goals == 1 else 8
        elif name == DIMENSIONS[4]:
            info = 35 if claim else 8
            action_count = int(f["action_count"])
            target = 30 if action_count >= 3 else 20 if action_count >= 1 else 8
        else:
            info = (28 if observed else 8) + (7 if claim else 0)
            target = TARGET_POINTS[str(f["target_status"])]
        information, attainment = js_round(info / 35 * 40), target * 2
        cap = 100
        notes: list[str] = []
        if info <= 8:
            cap = 49
            notes.append("核心内容未体现，分项封顶49")
        if name == "课程学习" and targets["required_credits"] is None:
            cap = min(cap, 79)
            notes.append("未提供培养方案学分要求，课程项封顶79")
        if f["target_status"] == "未达标" and (
            name == "课程学习"
            or name == "科研训练"
            and bool(targets["submission_hard"])
        ):
            cap = min(cap, 59)
            notes.append("硬性目标未达标，分项封顶59")
        suggestion_val = f.get("suggestion", "")
        result.append(
            {
                "name": name,
                "information": information,
                "target": attainment,
                "score": min(cap, information + attainment),
                "cap": cap,
                "weight": weights[name],
                "basis": f["basis"],
                "suggestion": suggestion_val if isinstance(suggestion_val, str) else "",
                "caps": notes,
            }
        )
    total = js_round(sum(int(d["score"]) * float(d["weight"]) / 100 for d in result))
    return {
        "rule_version": rules["version"],
        "source": "model_facts_rules",
        "dimensions": result,
        "total": total,
        "suggested_conclusion": "合格" if total >= 60 else "不合格",
        "warnings": [
            "沿用年度报告规则：≥60分建议合格，最终结论须教师确认；不是正式培养资格认定。"
        ],
    }
