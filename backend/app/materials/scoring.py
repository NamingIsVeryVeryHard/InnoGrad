from datetime import date, timedelta
from decimal import Decimal
import re
from typing import Any, Iterable

from .facts import Evidence as PageEvidence
from .facts import Facts, Observation, PipelineError


RULE_VERSION = "annual-six-v1-trial"
_YEAR_RANGE = r"(?<!\d)(20\d{2})(?:年)?[-‐‑–—－~/～至到](20\d{2})(?!\d)"
_ACADEMIC_YEAR = re.compile(
    _YEAR_RANGE + r"(?:学年|年度|年|academic-?year)?", re.IGNORECASE
)
_PARTIAL_COVERAGE = re.compile(
    r"截至|截止|迄至|[至到]\s*(?:\d{1,2}\s*月|20\d{2}[-/.]\d{1,2}|20\d{2}年\d{1,2}月)"
    r"|[上下](?:半学年|半学期|学期)|第?[一二12]学期"
    r"|\b(?:as of|up to|through|until|semester|quarter)\b"
    r"|\bto\s+(?:\d{1,2}\b|20\d{2}[-/.]\d{1,2}|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)",
    re.IGNORECASE,
)
_FULL_YEAR = re.compile(
    rf"(?:{_YEAR_RANGE}\s*(?:学年|年度)\s*)?(?:全年|全学年|整个学年|整个年度)"
    r"|\b(?:full|entire|whole)\s+(?:20\d{2}\s*[-–—]\s*20\d{2}\s+)?(?:academic[ -])?year\b",
    re.IGNORECASE,
)
_EVIDENCE_DATE = re.compile(r"(?<!\d)(20\d{2})(?:-|年)(\d{1,2})(?:-|月)(\d{1,2})(?!\d)")
_SENTENCE_BREAK = re.compile(r"[。！？；!?;\n]|\.(?=\s|$)")
WEIGHTS = {
    "balanced": (10, 16, 16, 12, 10, 12),
    "evidence-strict": (8, 20, 18, 12, 8, 10),
    "early-stage": (16, 14, 10, 10, 8, 4),
    "graduation-stage": (6, 18, 20, 12, 10, 20),
}
DIMENSION_NAMES = (
    "年级与年度目标",
    "科研训练",
    "课题进展与个人贡献",
    "智能教育契合度",
    "学术交流",
    "实践落地",
)


def _normalize(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _valid_evidence(evidence: PageEvidence, pages: dict[str, dict[str, Any]]) -> bool:
    page = pages.get(evidence.page_id)
    return bool(
        page
        and (
            evidence.quote in page["text"]
            or _normalize(evidence.quote) in _normalize(page["text"])
        )
    )


def _context_dates(context: dict[str, Any]) -> tuple[str, str, str]:
    academic_year = int(context["academic_year"])
    start, end = f"{academic_year}-09-01", f"{academic_year + 1}-09-01"
    cutoff = context.get("cutoff") or end
    try:
        date.fromisoformat(cutoff)
    except ValueError as exc:
        raise PipelineError("统计截止日无效") from exc
    return start, end, cutoff


def score_rules(
    raw: dict[str, Any], context: dict[str, Any], pages: list[dict[str, Any]]
) -> dict[str, Any]:
    facts = Facts.model_validate(raw)
    if facts.student_id != context["student_id"]:
        raise PipelineError("材料身份与任务身份不一致")
    page_map = {p["id"]: p for p in pages}
    valid = lambda e: _valid_evidence(e, page_map)
    if not any(
        valid(e) and _normalize(e.quote).find(_normalize(context["student_id"])) >= 0
        for e in facts.identity_evidence
    ):
        raise PipelineError("身份缺少可定位的原文证据")
    start, end, cutoff = _context_dates(context)
    accepted = []
    evidenced = set()
    issues = []
    for observation in facts.observations:
        evidence_ok = all(valid(e) for e in observation.evidence)
        if not evidence_ok or observation.value is None:
            issues.append(
                {
                    "code": "evidence_or_value",
                    "factId": observation.id,
                    "message": "事实未知或引用不存在",
                }
            )
        if evidence_ok:
            evidenced.add(observation.id)
            if observation.value is not None:
                accepted.append(observation)
    current = lambda o: (
        o.date is not None and start <= o.date < end and o.date <= cutoff
    )

    def boolean(
        metric: str, event_id: str | None = None, cumulative: bool = False
    ) -> tuple[Decimal | None, list[str]]:
        rows = [
            o
            for o in facts.observations
            if o.metric == metric and (event_id is None or o.event_id == event_id)
        ]
        selected = [
            o
            for o in rows
            if o in accepted
            and (
                (o.date is not None and o.date <= cutoff) if cumulative else current(o)
            )
        ]
        if (
            not rows
            or len(selected) != len(rows)
            or len({o.value for o in selected}) > 1
        ):
            return None, [o.id for o in rows]
        return Decimal(1 if selected[0].value else 0), [o.id for o in selected]

    coverage_cutoff = min(
        cutoff, (date.fromisoformat(end) - timedelta(days=1)).isoformat()
    )

    def coverage_year(observation: Observation) -> int | None:
        documents = {
            page_map[e.page_id].get("document_id", e.page_id)
            for e in observation.evidence
        }
        if len(documents) != 1:
            return None
        if observation.coverage_period is None:
            # With no model-supplied period, use only a year named in the full-year declaration.
            years = {
                int(match[1])
                for evidence in observation.evidence
                for declaration in _FULL_YEAR.finditer(evidence.quote)
                for match in _ACADEMIC_YEAR.finditer(_normalize(declaration[0]))
                if int(match[2]) == int(match[1]) + 1
            }
            return years.pop() if len(years) == 1 else None
        period = _normalize(observation.coverage_period)
        match = _ACADEMIC_YEAR.fullmatch(period)
        if not match or int(match[2]) != int(match[1]) + 1:
            return None
        literal = re.compile(rf"(?<!\d){re.escape(period)}(?!\d)", re.IGNORECASE)
        if not any(literal.search(_normalize(e.quote)) for e in observation.evidence):
            return None
        return int(match[1])

    def covers_full_year(observation: Observation) -> bool:
        for evidence in observation.evidence:
            if _PARTIAL_COVERAGE.search(evidence.quote):
                return False
            quote = _normalize(evidence.quote)
            if any(
                quote in _normalize(sentence) and _PARTIAL_COVERAGE.search(sentence)
                for sentence in _SENTENCE_BREAK.split(page_map[evidence.page_id]["text"])
            ):
                return False
        return any(_FULL_YEAR.search(e.quote) for e in observation.evidence)

    def quoted_cutoff(observation: Observation) -> bool:
        return any(
            f"{year}-{int(month):02d}-{int(day):02d}" == observation.date
            for evidence in observation.evidence
            for year, month, day in _EVIDENCE_DATE.findall(_normalize(evidence.quote))
        )

    def count(
        metric: str, complete: str, target: int
    ) -> tuple[Decimal | None, list[str]]:
        rows = [
            o
            for o in facts.observations
            if o.metric == metric and (o.date is None or current(o))
        ]
        groups: dict[str, list[Observation]] = {}
        for row in rows:
            groups.setdefault(row.event_id, []).append(row)
        good = [
            group
            for group in groups.values()
            if all(o in accepted and current(o) for o in group)
            and len({o.value for o in group}) == 1
            and group[0].value is True
        ]
        unresolved = any(
            any(o not in accepted or o.date is None for o in group)
            or len({o.value for o in group}) > 1
            for group in groups.values()
        )
        coverage_rows = []
        coverage_confirmed = []
        for row in facts.observations:
            if row.metric != complete:
                continue
            year = coverage_year(row) if row.id in evidenced else None
            if year is not None and year != int(context["academic_year"]):
                continue
            if year is None and row.date is not None and not start <= row.date < end:
                continue
            coverage_rows.append(row)
            if row not in accepted:
                continue
            if row.date is None:
                if year is not None and covers_full_year(row):
                    coverage_confirmed.append(row)
            elif (
                (year is not None or row.coverage_period is None)
                and coverage_cutoff <= row.date <= end
                and quoted_cutoff(row)
            ):
                coverage_confirmed.append(row)
        coverage_ids = [row.id for row in coverage_rows]
        ids = [o.id for group in good for o in group] + coverage_ids
        if len(good) >= target:
            return Decimal(1), ids
        if (
            unresolved
            or not coverage_confirmed
            or len(coverage_rows) != len(coverage_confirmed)
            or any(row.value is not True for row in coverage_confirmed)
        ):
            return None, [o.id for o in rows] + coverage_ids
        return Decimal(len(good)) / Decimal(target), ids

    def combine(
        parts: Iterable[tuple[Decimal | None, list[str]]], coefficients: Iterable[int]
    ) -> tuple[Decimal | None, list[str]]:
        values, ids = list(parts), []
        for _, item_ids in values:
            ids.extend(item_ids)
        if any(value is None for value, _ in values):
            return None, ids
        total = sum(
            (
                value * Decimal(weight)
                for (value, _), weight in zip(values, coefficients)
            ),
            Decimal(0),
        )
        return total, ids

    def planned(kind: str) -> tuple[Decimal | None, list[str]]:
        plans = [
            p
            for p in context.get("plans", [])
            if p.get("kind") == kind
            and start <= p.get("due", "") < end
            and p.get("due", "") <= cutoff
        ]
        if not plans:
            return None, []
        denominator = sum((Decimal(str(p["weight"])) for p in plans), Decimal(0))
        parts = [boolean(kind, p["id"]) for p in plans]
        value, ids = combine(parts, [int(p["weight"]) for p in plans])
        return (value / denominator if value is not None else None), ids

    d1 = planned("goal")
    d2 = combine(
        [
            count("training", "training_complete", 2),
            count("submission", "submission_complete", 1),
        ],
        [60, 40],
    )
    contribution = combine(
        [
            boolean(metric)
            for metric in (
                "contribution_role",
                "contribution_artifact",
                "contribution_link",
            )
        ],
        [1, 1, 1],
    )
    d3 = combine(
        [
            planned("delivery"),
            (
                contribution[0] / Decimal(3) if contribution[0] is not None else None,
                contribution[1],
            ),
        ],
        [70, 30],
    )
    d4 = combine(
        [
            boolean(metric)
            for metric in (
                "education_problem",
                "education_scene",
                "education_method",
                "education_validation",
            )
        ],
        [25, 25, 25, 25],
    )
    d5 = combine(
        [
            count("attendance", "attendance_complete", 6),
            count("sharing", "sharing_complete", 2),
        ],
        [60, 40],
    )
    practice = [
        boolean(metric, context.get("practice_id"), True)
        if context.get("practice_id")
        else (None, [])
        for metric in (
            "practice_artifact",
            "practice_test",
            "practice_trial",
            "practice_delivery",
            "practice_effect",
        )
    ]
    if any(value == Decimal(1) for value, _ in practice):
        first_missing = next(
            (index for index, (value, _) in enumerate(practice) if value != Decimal(1)),
            None,
        )
        if first_missing is not None and any(
            value == Decimal(1) for value, _ in practice[first_missing + 1 :]
        ):
            issues.append(
                {"code": "practice_dependency", "message": "实践阶段前置条件未满足"}
            )
            practice = [
                (None if index >= first_missing else value, fact_ids)
                for index, (value, fact_ids) in enumerate(practice)
            ]
    d6 = combine(practice, [20, 20, 20, 20, 20])
    parts = [d1, d2, d3, d4, d5, d6]
    template = context.get("template", "balanced")
    if template == "evidence-strict":
        parts = [(None, ids) for _, ids in parts]
        issues.append(
            {"code": "review_required", "message": "证据严格模板需人工逐项确认"}
        )
    pages_need_review = any(p["quality"] != "accepted" for p in pages)
    if pages_need_review:
        issues.append(
            {
                "code": "ocr_quality_notice",
                "message": "存在 OCR 质量提示，需保留人工核对状态",
            }
        )
    weights = WEIGHTS[template]
    total_value, _ = combine(parts, weights)
    total = total_value / Decimal(sum(weights)) if total_value is not None else None
    formulas = [
        "100×目标完成率",
        "60×训练/2+40×投稿/1",
        "70×交付完成率+30×贡献证据均值",
        "25×四项教育场景证据",
        "60×参与/6+40×分享/2",
        "20×五个实践阶段",
    ]
    dimensions = {}
    for index, ((value, ids), name, formula) in enumerate(
        zip(parts, DIMENSION_NAMES, formulas), 1
    ):
        dimensions[f"D{index}"] = {
            "name": name,
            "score": f"{value:.2f}" if value is not None else None,
            "exact": str(value) if value is not None else None,
            "factIds": ids,
            "reason": None if value is not None else "必要事实/计划缺失、冲突或待核对",
            "formula": formula,
        }
    reading = count("reading", "reading_complete", 50)
    return {
        "ruleVersion": RULE_VERSION,
        "mode": "material_preliminary",
        "template": template,
        "weights": {"numerators": weights, "denominator": sum(weights)},
        "dimensions": dimensions,
        "total": f"{total:.2f}" if total is not None else None,
        "totalExact": str(total) if total is not None else None,
        "band": (
            "建议目标完成度较高"
            if total is not None and total >= 80 and cutoff == end
            else "部分建议目标需跟进"
            if total is not None and total >= 60 and cutoff == end
            else "建议优先核对目标差距"
            if total is not None and cutoff == end
            else None
        ),
        "scorableDimensions": sum(value is not None for value, _ in parts),
        "issues": issues,
        "basicChecks": {
            "reading": {
                "target": 50,
                "status": "unknown"
                if pages_need_review or reading[0] is None
                else ("met" if reading[0] == Decimal(1) else "unmet"),
                "factIds": reading[1],
            },
            "credits": {"status": "unknown", "reason": "未提供学校培养方案"},
        },
        "reviewRequired": True,
    }
