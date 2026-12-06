"""Annual-report rubric 2026.9 reused by midterm assessment, not a new rubric."""
from decimal import Decimal, ROUND_HALF_UP

DIMENSIONS = ["年级与年度目标", "课程学习", "文献阅读", "科研训练", "课题进展与个人贡献",
              "智能教育契合度", "学术交流", "实践落地"]
PROFILES = {
    "balanced": [10, 12, 12, 16, 16, 12, 10, 12],
    "evidence-strict": [8, 12, 12, 20, 18, 12, 8, 10],
    "early-stage": [16, 20, 18, 14, 10, 10, 8, 4],
    "graduation-stage": [6, 6, 8, 18, 20, 12, 10, 20],
}
PROFILE_NAMES = {"balanced": "综合平衡", "evidence-strict": "证据严格",
                 "early-stage": "博一博二培养", "graduation-stage": "毕业阶段成果"}
TARGET_POINTS = {"达标": 30, "部分达标": 20, "未达标": 5, "待核验": 20,
                 "未体现": 5, "信息不足": 20}


def js_round(value):
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def annual_requirements(profile="balanced", required_credits=None):
    return {
        "kind": "midterm", "version": "annual-rubric-2026.9-midterm-v1",
        "required_fields": ["title", "summary", "plan"], "attachment_required": True,
        "review_policy": "assessment_manual", "profile": profile,
        "weights": dict(zip(DIMENSIONS, PROFILES[profile])),
        "targets": {"required_credits": required_credits, "literature": 50,
                    "submissions": 1, "submission_hard": False, "academic_events": None},
        "instructions": "中期考核沿用年度报告八项指标。信息完整度40分、目标达成度60分；"
            "不设证据强度或具体性分。核对年级目标、课程、阅读、科研、贡献、智能教育、交流、落地。"
            "文献50篇/学年及高水平投稿1次/学年是建议，不是单独否决条件。"
            "未配置学分不得虚构培养标准。AI写作仅提示风险，不确定性判定、不计入八项得分。",
    }


def score_annual(facts, rules):
    """Facts classified by model/teacher; scores computed locally as in legacy rubric."""
    if {x["name"] for x in facts} != set(DIMENSIONS) or len(facts) != 8:
        raise ValueError("必须包含且仅包含年度报告八项指标")
    result = []
    by_name = {f["name"]: f for f in facts}
    for name in DIMENSIONS:
        f = by_name[name]
        claim, observed = bool(f["claim_present"]), bool(f["observed_present"])
        if name == DIMENSIONS[0]:
            goals, grade = f["goal_count"], f["grade_known"]
            info = (35 if goals >= 2 else 29 if goals == 1 else 20) if grade else 18 if goals else 8
            target = 30 if goals >= 2 else 22 if goals == 1 else 8
        elif name == DIMENSIONS[4]:
            info = 35 if claim else 8
            target = 30 if f["action_count"] >= 3 else 20 if f["action_count"] >= 1 else 8
        else:
            info = (28 if observed else 8) + (7 if claim else 0)
            target = TARGET_POINTS[f["target_status"]]
        information, attainment = js_round(info / 35 * 40), target * 2
        cap, notes = 100, []
        if info <= 8:
            cap = 49
            notes.append("核心内容未体现，分项封顶49")
        if name == "课程学习" and rules["targets"]["required_credits"] is None:
            cap = min(cap, 79)
            notes.append("未提供培养方案学分要求，课程项封顶79")
        if f["target_status"] == "未达标" and (name == "课程学习" or
                name == "科研训练" and rules["targets"]["submission_hard"]):
            cap = min(cap, 59)
            notes.append("硬性目标未达标，分项封顶59")
        result.append({"name": name, "information": information, "target": attainment,
                       "score": min(cap, information + attainment), "cap": cap,
                       "weight": rules["weights"][name], "basis": f["basis"],
                       "suggestion": f.get("suggestion", ""), "caps": notes})
    total = js_round(sum(d["score"] * d["weight"] / 100 for d in result))
    return {"rule_version": rules["version"], "source": "model_facts_rules",
            "dimensions": result, "total": total,
            "suggested_conclusion": "合格" if total >= 60 else "不合格",
            "warnings": ["沿用年度报告规则：≥60分建议合格，最终结论须教师确认；不是正式培养资格认定。"]}
