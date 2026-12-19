"""Exception triage for scholarship and midterm assessments.

Returns blocking manual-review reasons only for concrete anomalies while
allowing clean deterministic rules-mode and verified agent-mode paths to pass.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, TypeGuard, cast

from pydantic import ValidationError

from ..submissions.review import Check, Evidence, validate_evidence
from .agent import SCHOLARSHIP_RESEARCH_UNSUPPORTED_WARNING, research_quotes_supported
from .annual import DIMENSIONS, audit_annual_evidence, js_round
from .rules import ASSESSMENT_KINDS, SCORE_FIELDS, clean, normalized_title, totals

_RESEARCH_SCORE_KEYS = (
    "strategy",
    "contribution",
    "importance",
    "completion",
    "application",
)
_SERVICE_SCORE_KEYS = ("student_work", "social_service")
_DIMENSION_SET = frozenset(DIMENSIONS)
_IGNORED_CHECK_RULES = frozenset(
    {"ATTACHMENT_READABILITY", "FORM_COMPLETENESS", "OCR_TEXT_EXTRACTION"}
)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return cast(Mapping[str, Any], obj).get(key, default)
    return getattr(obj, key, default)


def _as_mapping(value: Any) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return cast(Mapping[str, Any], value)
    return {}


def _as_list(value: Any) -> list[Any]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(cast(Sequence[Any], value))
    return []


def _as_mapping_list(value: Any) -> list[Mapping[str, Any]]:
    return [
        cast(Mapping[str, Any], item)
        for item in _as_list(value)
        if isinstance(item, Mapping)
    ]


def _nonempty_str(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(value.strip())


def _is_finite_number(value: Any) -> TypeGuard[int | float]:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _compact(text: str) -> tuple[str, str]:
    key = re.sub(r"\s+", "", text)
    return key, key.replace("-", "")


def _quote_in_text(quote: str, text: str) -> bool:
    if not quote or not text:
        return False
    q_key, q_dehyphen = _compact(quote)
    t_key, t_dehyphen = _compact(text)
    return bool(q_key and q_key in t_key) or bool(
        q_dehyphen and q_dehyphen in t_dehyphen
    )


def _quote_in_blocks(quote: str, blocks: Sequence[Mapping[str, Any]]) -> bool:
    return any(_quote_in_text(quote, str(block.get("text", ""))) for block in blocks)


def _snapshot(version: Any) -> Mapping[str, Any]:
    if version is None:
        return {}
    if isinstance(version, Mapping):
        mapping = cast(Mapping[str, Any], version)
        nested = mapping.get("snapshot")
        if isinstance(nested, Mapping):
            return cast(Mapping[str, Any], nested)
        if "requirements" in mapping or "form" in mapping:
            return mapping
        return {}
    snap = getattr(version, "snapshot", None)
    return cast(Mapping[str, Any], snap) if isinstance(snap, Mapping) else {}


def _effective_job_status(job: Any) -> str | None:
    status = _get(job, "status")
    result = _as_mapping(_get(job, "result"))
    if status == "succeeded" and result.get("assessment_error"):
        return "failed"
    return status if isinstance(status, str) else None


def _check_job(
    job: Any,
    kind: Any,
    suggestion_source: Any,
    reasons: list[str],
) -> tuple[str | None, list[Mapping[str, Any]]]:
    rules_scholarship = kind == "scholarship" and suggestion_source == "rules"
    if job is None:
        if not rules_scholarship:
            reasons.append("缺少自动评审作业，附件尚未完成解析核验")
        return ("rules" if rules_scholarship else None), []
    config = _as_mapping(_get(job, "config"))
    result = _as_mapping(_get(job, "result"))
    raw_mode = result.get("mode") or config.get("mode")
    mode = raw_mode if isinstance(raw_mode, str) else None
    status = _effective_job_status(job)
    if (
        status in ("failed", "cancelled")
        or _get(job, "error")
        or result.get("assessment_error")
    ):
        reasons.append("自动评审执行失败或已取消")
    elif status != "succeeded" and not (rules_scholarship and mode == "rules"):
        reasons.append("自动评审尚未完成")
    if _as_list(result.get("limitations")):
        reasons.append("附件解析存在限制或低置信度识别，需人工核对原件")
    checks = _as_mapping_list(result.get("checks"))
    for check in checks:
        rule_id = check.get("rule_id")
        conclusion = check.get("conclusion")
        limitations = _as_list(check.get("limitations"))
        if check.get("issue_kind") == "conflicting_evidence":
            reasons.append("材料核验发现冲突证据")
        if rule_id == "ATTACHMENT_READABILITY":
            if conclusion not in ("compliant", "not_applicable") or limitations:
                reasons.append("附件可读性检查未通过，需人工核对原件")
        elif rule_id == "FORM_COMPLETENESS":
            if conclusion == "non_compliant":
                reasons.append("表单必填项不完整")
        elif (
            (rule_id == "SEMANTIC_REVIEW" and mode == "rules")
            or rule_id in _IGNORED_CHECK_RULES
            or rule_id in _DIMENSION_SET
        ):
            continue
        elif conclusion == "non_compliant" or limitations:
            reasons.append("材料检查存在不符合项或核验限制")
    blocks = _as_mapping_list(result.get("blocks"))
    return mode, blocks


def _has_duplicate_keys(
    items: Sequence[Mapping[str, Any]],
    key_fn: Callable[[Mapping[str, Any]], str],
) -> bool:
    seen: set[str] = set()
    for item in items:
        key = key_fn(item)
        if not key:
            continue
        if key in seen:
            return True
        seen.add(key)
    return False


def _check_reference_duplicates(
    refs: Sequence[Mapping[str, Any]], reasons: list[str]
) -> None:
    seen_ids: set[str] = set()
    seen_papers: set[str] = set()
    seen_comps: set[str] = set()
    seen_sw: set[str] = set()
    for ref in refs:
        sub_id = ref.get("submission_id")
        if isinstance(sub_id, str) and sub_id:
            if sub_id in seen_ids:
                reasons.append("引用成果存在重复条目")
                return
            seen_ids.add(sub_id)
        if ref.get("recognition") != "archived":
            continue
        kind = ref.get("kind")
        ref_form = _as_mapping(ref.get("form"))
        if kind == "paper":
            key = normalized_title(str(ref_form.get("title", "")))
            if key and key in seen_papers:
                reasons.append("引用成果存在重复条目")
                return
            if key:
                seen_papers.add(key)
        elif kind == "competition":
            raw_name = ref_form.get("competition_name") or ref_form.get("title") or ""
            key = normalized_title(str(raw_name))
            if key and key in seen_comps:
                reasons.append("引用成果存在重复条目")
                return
            if key:
                seen_comps.add(key)
        elif (
            kind == "software_copyright"
            and ref_form.get("registration_status") == "registered"
        ):
            reg = normalized_title(str(ref_form.get("registration_number", "")))
            if reg and reg in seen_sw:
                reasons.append("引用成果存在重复条目")
                return
            if reg:
                seen_sw.add(reg)


def _check_scholarship_forms(
    raw_form: Mapping[str, Any],
    scoring_form: Mapping[str, Any] | None,
    refs: Sequence[Mapping[str, Any]],
    suggestion: Mapping[str, Any] | None,
    reasons: list[str],
) -> Mapping[str, Any]:
    active_form = scoring_form if scoring_form is not None else raw_form
    raw_papers = _as_mapping_list(raw_form.get("papers"))
    raw_comps = _as_mapping_list(raw_form.get("competitions"))
    active_papers = _as_mapping_list(active_form.get("papers"))
    active_comps = _as_mapping_list(active_form.get("competitions"))
    sugg_papers = _as_mapping_list((suggestion or {}).get("papers"))
    sugg_comps = _as_mapping_list((suggestion or {}).get("competitions"))

    if (
        _has_duplicate_keys(
            raw_papers, lambda p: normalized_title(str(p.get("title", "")))
        )
        or _has_duplicate_keys(
            active_papers, lambda p: normalized_title(str(p.get("title", "")))
        )
        or _has_duplicate_keys(
            sugg_papers, lambda p: normalized_title(str(p.get("title", "")))
        )
    ):
        reasons.append("申报论文存在重复条目（归一化标题重复）")
    if (
        _has_duplicate_keys(
            raw_comps, lambda c: normalized_title(str(c.get("name", "")))
        )
        or _has_duplicate_keys(
            active_comps, lambda c: normalized_title(str(c.get("name", "")))
        )
        or _has_duplicate_keys(
            sugg_comps, lambda c: normalized_title(str(c.get("name", "")))
        )
    ):
        reasons.append("申报竞赛存在重复条目（归一化名称重复）")
    _check_reference_duplicates(refs, reasons)

    if scoring_form is not None:
        raw_paper_map: dict[str, Mapping[str, Any]] = {
            key: p
            for p in raw_papers
            if (key := normalized_title(str(p.get("title", ""))))
        }
        scoring_paper_map: dict[str, Mapping[str, Any]] = {
            key: p
            for p in active_papers
            if (key := normalized_title(str(p.get("title", ""))))
        }
        if set(raw_paper_map) - set(scoring_paper_map):
            reasons.append(
                "申报论文与有效归档引用不一致，存在未匹配或不在批次范围内的论文"
            )
        for key, raw_p in raw_paper_map.items():
            scored_p = scoring_paper_map.get(key)
            if (
                scored_p is not None
                and raw_p.get("status") not in (None, "", "unknown")
                and scored_p.get("status") not in (None, "", "unknown")
                and raw_p.get("status") != scored_p.get("status")
            ):
                reasons.append("申报论文发表状态与已归档成果记录冲突")
                break
        raw_comp_keys = {
            key for c in raw_comps if (key := normalized_title(str(c.get("name", ""))))
        }
        scoring_comp_keys = {
            key
            for c in active_comps
            if (key := normalized_title(str(c.get("name", ""))))
        }
        if raw_comp_keys - scoring_comp_keys:
            reasons.append(
                "申报竞赛与有效归档引用不一致，存在未匹配或不在批次范围内的竞赛"
            )
        if (
            (raw_form.get("patent_preliminary") or 0) > 0
            or (raw_form.get("patent_application_only") or 0) > 0
        ) and (
            (scoring_form.get("patent_preliminary") or 0) == 0
            and (scoring_form.get("patent_application_only") or 0) == 0
        ):
            reasons.append("批次规则未纳入专利自动计分，申报专利需人工核定")
        if (raw_form.get("software_count") or 0) != (
            scoring_form.get("software_count") or 0
        ):
            reasons.append("申报软件著作权数量与已登记归档成果数量不一致")
    elif refs:
        ref_paper_status: dict[str, set[str]] = {}
        for ref in refs:
            if ref.get("recognition") == "archived" and ref.get("kind") == "paper":
                ref_form = _as_mapping(ref.get("form"))
                key = normalized_title(str(ref_form.get("title", "")))
                status = str(ref_form.get("publication_status") or "").strip()
                if key and status and status != "unknown":
                    ref_paper_status.setdefault(key, set()).add(status)
        for p in raw_papers:
            key = normalized_title(str(p.get("title", "")))
            declared = str(p.get("status") or "").strip()
            archived_statuses = ref_paper_status.get(key)
            if (
                declared
                and declared != "unknown"
                and archived_statuses
                and declared not in archived_statuses
            ):
                reasons.append("申报论文发表状态与已归档成果记录冲突")
                break

    for p in active_papers:
        if p.get("status") == "unknown":
            reasons.append("论文发表状态未明确，需人工核定")
        if p.get("affiliation") == "unknown":
            reasons.append("论文第一作者单位未明确，需人工核定")
    for c in active_comps:
        if (
            c.get("level") == "unknown"
            or c.get("award") == "unknown"
            or c.get("role") == "unknown"
        ):
            reasons.append("竞赛层次、获奖等级或本人角色未明确，需人工核定")
        if c.get("role") == "member" and c.get("team_size") is None:
            reasons.append("团队竞赛人数未明确，需人工核定")
    return active_form


def _verify_scholarship_evidence(
    suggestion: Mapping[str, Any],
    active_form: Mapping[str, Any],
    blocks: Sequence[Mapping[str, Any]],
    research_scored: bool,
    reasons: list[str],
) -> None:
    research_raw = str(active_form.get("research_application") or "")
    service_raw = str(active_form.get("student_service") or "")
    raw_evidence = _as_list(suggestion.get("evidence"))
    research_quotes: list[str] = []
    invalid_evidence = False
    for item in raw_evidence:
        if not isinstance(item, Mapping):
            invalid_evidence = True
            continue
        entry = cast(Mapping[str, Any], item)
        label = entry.get("label")
        quote = entry.get("quote")
        source = entry.get("source")
        if not (
            _nonempty_str(label) and _nonempty_str(quote) and _nonempty_str(source)
        ):
            invalid_evidence = True
            continue
        in_research = _quote_in_text(quote, research_raw)
        in_service = _quote_in_text(quote, service_raw)
        in_blocks = _quote_in_blocks(quote, blocks)
        if not (in_research or in_service or in_blocks):
            invalid_evidence = True
            continue
        tag = f"{label} {source}"
        if "科研" in tag or "应用" in tag or (in_research and not in_service):
            research_quotes.append(quote)
    if invalid_evidence:
        reasons.append("主观评分引用的原文无法在提交材料中查证")
    reason_map = _as_mapping(suggestion.get("reasons"))
    scores = _as_mapping(suggestion.get("scores"))
    if research_scored:
        has_reason = all(
            _nonempty_str(reason_map.get(k))
            for k in _RESEARCH_SCORE_KEYS
            if _is_finite_number(scores.get(k)) and float(scores[k]) > 0
        )
        if not research_quotes or not has_reason:
            reasons.append("科研应用主观评分缺少可查证原文依据")
        else:
            supported, planned_only = research_quotes_supported(research_quotes)
            if not supported:
                if planned_only:
                    reasons.append(
                        "科研应用主观评分仅引用计划陈述，缺少可核对实绩事实，需教师单独复核"
                    )
                else:
                    reasons.append(
                        "科研应用主观评分缺少对应可核对的原文事实，需教师单独复核"
                    )


def _check_scholarship_suggestion(
    suggestion: Mapping[str, Any],
    active_form: Mapping[str, Any],
    blocks: Sequence[Mapping[str, Any]],
    reasons: list[str],
) -> None:
    source = suggestion.get("source")
    total = suggestion.get("total")
    if source == "pending" or not _is_finite_number(total):
        reasons.append("自动评分尚未完成，缺少总分结果")
        return
    scores = _as_mapping(suggestion.get("scores"))
    parsed_scores: dict[str, float] = {}
    for k, (_, maximum) in SCORE_FIELDS.items():
        val = scores.get(k)
        if not _is_finite_number(val) or not 0 <= float(val) <= maximum:
            reasons.append("奖学金分项评分不完整或超出上限")
            return
        parsed_scores[k] = float(val)
    if set(scores) != set(SCORE_FIELDS):
        reasons.append("奖学金分项评分不完整或超出上限")
        return
    expected_total = totals(parsed_scores)["total"]
    if abs(float(total) - expected_total) > 0.05:
        reasons.append("奖学金分项合计与总分不一致")
    research_text = clean(active_form.get("research_application", ""))
    service_text = clean(active_form.get("student_service", ""))
    research_scored = any(parsed_scores[k] > 0 for k in _RESEARCH_SCORE_KEYS)
    service_scored = any(parsed_scores[k] > 0 for k in _SERVICE_SCORE_KEYS)
    if not research_text and research_scored:
        reasons.append("科研应用栏为空但存在非零主观评分")
    if not service_text and service_scored:
        reasons.append("学生工作与社会服务栏为空但存在非零主观评分")
    if source == "rules" and research_text:
        reasons.append("规则模式仅对科研应用主观栏作关键词预评分，需模型或教师核定")
    if source != "teacher":
        warnings_list = [str(w) for w in _as_list(suggestion.get("warnings"))]
        if research_text and SCHOLARSHIP_RESEARCH_UNSUPPORTED_WARNING in warnings_list:
            reasons.append("科研应用主观评分缺少对应可核对的原文事实，需教师单独复核")
        if research_scored:
            _verify_scholarship_evidence(
                suggestion, active_form, blocks, research_scored, reasons
            )


def _check_midterm(
    requirements: Mapping[str, Any],
    suggestion: Mapping[str, Any] | None,
    blocks: Sequence[Mapping[str, Any]],
    reasons: list[str],
) -> None:
    targets = _as_mapping(requirements.get("targets"))
    if targets.get("required_credits") is None:
        reasons.append("未配置培养方案学分要求，课程学习规则不明确")
    weights = _as_mapping(requirements.get("weights"))
    parsed_weights: dict[str, float] = {}
    weights_valid = set(weights) == set(DIMENSIONS)
    if weights_valid:
        for name in DIMENSIONS:
            w_val = weights.get(name)
            if not _is_finite_number(w_val) or float(w_val) < 0:
                weights_valid = False
                break
            parsed_weights[name] = float(w_val)
    if weights_valid and js_round(sum(parsed_weights.values())) != 100:
        weights_valid = False
    if not weights_valid:
        reasons.append("中期考核权重配置不完整或总和不为100")
    if suggestion is None:
        return
    source = suggestion.get("source")
    total = suggestion.get("total")
    if source == "pending" or not _is_finite_number(total):
        reasons.append("自动评分尚未完成，缺少总分结果")
        return
    dimensions = _as_mapping_list(suggestion.get("dimensions"))
    by_name: dict[str, Mapping[str, Any]] = {}
    for d in dimensions:
        d_name = d.get("name")
        if isinstance(d_name, str):
            by_name[d_name] = d
    if len(dimensions) != len(DIMENSIONS) or set(by_name) != set(DIMENSIONS):
        reasons.append("中期考核八项指标评分不完整")
        return
    dim_scores: dict[str, float] = {}
    for name in DIMENSIONS:
        dim = by_name[name]
        info, target, score = (
            dim.get("information"),
            dim.get("target"),
            dim.get("score"),
        )
        if (
            not _is_finite_number(info)
            or not _is_finite_number(target)
            or not _is_finite_number(score)
            or not 0 <= float(info) <= 40
            or not 0 <= float(target) <= 60
            or not 0 <= float(score) <= 100
        ):
            reasons.append("中期考核八项指标评分不完整")
            return
        dim_scores[name] = float(score)
        basis = dim.get("basis")
        if not _nonempty_str(basis) or basis.strip() == "尚未完成语义审核":
            reasons.append("中期考核分项缺少评分依据")
        cap = dim.get("cap")
        if _is_finite_number(cap) and float(cap) <= 59:
            reasons.append("中期考核存在核心内容未体现或未达标指标")
    if weights_valid:
        expected = js_round(
            sum(dim_scores[name] * parsed_weights[name] / 100 for name in DIMENSIONS)
        )
        if expected != js_round(total):
            reasons.append("中期考核加权总分与分项得分不一致")
    if source != "teacher":
        facts = _as_mapping_list(suggestion.get("facts"))
        fact_by_name: dict[str, Mapping[str, Any]] = {}
        for f in facts:
            f_name = f.get("name")
            if isinstance(f_name, str):
                fact_by_name[f_name] = f
        if len(facts) != len(DIMENSIONS) or set(fact_by_name) != set(DIMENSIONS):
            reasons.append("中期考核缺少完整的八项事实提取结果")
        else:
            checks_to_verify: list[Check] = []
            for name in DIMENSIONS:
                fact = fact_by_name[name]
                status = fact.get("target_status")
                if status in ("待核验", "信息不足"):
                    reasons.append("中期考核存在待核验或信息不足的指标")
                elif status == "未达标":
                    reasons.append("中期考核存在核心内容未体现或未达标指标")
                positive = bool(
                    fact.get("claim_present")
                    or fact.get("observed_present")
                    or fact.get("grade_known")
                    or (fact.get("goal_count") or 0) > 0
                    or (fact.get("action_count") or 0) > 0
                    or status in ("达标", "部分达标")
                )
                ev_list = _as_mapping_list(fact.get("evidence"))
                if positive and not ev_list:
                    reasons.append("中期考核存在缺少原文引用的评分事实")
                elif ev_list:
                    try:
                        parsed_ev = [Evidence.model_validate(e) for e in ev_list]
                        checks_to_verify.append(
                            Check(
                                rule_id=name,
                                conclusion="compliant",
                                severity="info",
                                explanation=str(fact.get("basis") or name),
                                evidence=parsed_ev,
                            )
                        )
                    except ValidationError:
                        reasons.append("中期考核引用的原文无法在附件中查证")
            if checks_to_verify:
                if not blocks:
                    reasons.append("中期考核引用的原文无法在附件中查证")
                else:
                    try:
                        validate_evidence(checks_to_verify, blocks)
                    except ValueError:
                        reasons.append("中期考核引用的原文无法在附件中查证")
            audit = audit_annual_evidence(facts)
            if audit["overused_quotes"]:
                reasons.append(
                    "中期考核存在同一原文片段被多个分项反复滥用，需教师单独复核"
                )
            unsupported_dims: list[str] = list(audit["unsupported_dimensions"])
            if unsupported_dims:
                dims_text = "、".join(unsupported_dims[:4])
                reasons.append(
                    f"中期考核分项主张缺少对应可核对的原文事实（{dims_text}），需教师单独复核"
                )
            planned_dims: list[str] = list(audit["planned_only_dimensions"])
            if planned_dims:
                dims_text = "、".join(planned_dims[:4])
                reasons.append(
                    f"中期考核分项仅引用计划陈述而缺少已完成原文事实（{dims_text}），需教师单独复核"
                )
        if "evidence" in suggestion:
            for item in _as_list(suggestion.get("evidence")):
                if not isinstance(item, Mapping):
                    reasons.append("中期考核引用的原文无法在附件中查证")
                    break
                entry = cast(Mapping[str, Any], item)
                if not (
                    _nonempty_str(entry.get("label"))
                    and _nonempty_str(entry.get("quote"))
                    and _nonempty_str(entry.get("source"))
                ):
                    reasons.append("中期考核引用的原文无法在附件中查证")
                    break
                if blocks and not _quote_in_blocks(str(entry["quote"]), blocks):
                    reasons.append("中期考核引用的原文无法在附件中查证")
                    break
    if suggestion.get("suggested_conclusion") == "不合格" or float(total) < 60:
        reasons.append("中期考核建议不合格（总分低于60），需人工复核")


def review_reasons(
    version: Any,
    suggestion: Mapping[str, Any] | None,
    job: Any,
) -> list[str]:
    """Return concrete blocking anomalies requiring separate manual review, or [] on clean paths."""
    reasons: list[str] = []
    snapshot = _snapshot(version)
    requirements = _as_mapping(snapshot.get("requirements"))
    kind = requirements.get("kind")
    suggestion_map = suggestion if isinstance(suggestion, Mapping) else None
    suggestion_source = (
        suggestion_map.get("source") if suggestion_map is not None else None
    )

    _, blocks = _check_job(job, kind, suggestion_source, reasons)
    if not snapshot:
        reasons.append("缺少提交版本快照")
        return list(dict.fromkeys(reasons))

    if kind not in ASSESSMENT_KINDS:
        reasons.append("评审规则类别不明确")
    if not _nonempty_str(requirements.get("version")):
        reasons.append("评审规则版本不明确")
    if not _as_list(snapshot.get("file_ids")):
        reasons.append("缺少必需的评审附件")
    if snapshot.get("late"):
        reasons.append("逾期提交，需人工复核")

    refs = _as_mapping_list(snapshot.get("references"))
    if any(r.get("recognition") != "archived" for r in refs):
        reasons.append("存在尚未归档认定的引用成果")

    if suggestion_map is None:
        reasons.append("缺少自动评分建议")
    else:
        sugg_version = suggestion_map.get("rule_version")
        req_version = requirements.get("version")
        if sugg_version and req_version and sugg_version != req_version:
            reasons.append("评分结果与任务冻结规则版本不一致")

    if kind == "scholarship":
        raw_form = _as_mapping(snapshot.get("form"))
        raw_scoring = snapshot.get("scoring_form")
        scoring_form = (
            cast(Mapping[str, Any], raw_scoring)
            if isinstance(raw_scoring, Mapping)
            else None
        )
        active_form = _check_scholarship_forms(
            raw_form, scoring_form, refs, suggestion_map, reasons
        )
        if suggestion_map is not None:
            _check_scholarship_suggestion(suggestion_map, active_form, blocks, reasons)
    elif kind == "midterm":
        _check_midterm(requirements, suggestion_map, blocks, reasons)

    return list(dict.fromkeys(reasons))
