"""年度报告的版本内疑点、分流和权限投影。"""

from typing import Any, cast

from sqlalchemy import and_, or_, select

from ..db import AIJob, AnnualReview, Submission, User, Version
from ..model_client.requests import SEMANTIC_REVIEW_MODES
from .annual_references import RULE_PREFIX, merge_order_issues
from .review import Check, Evidence, validate_evidence

MAX_ATTEMPTS = 3
LOCAL_CHECKS = {"ATTACHMENT_READABILITY", "FORM_COMPLETENESS", "OCR_TEXT_EXTRACTION"}
SYSTEM_ISSUES = {
    "REVIEW_CHECK_COMPLETENESS",
    "REVIEW_EVIDENCE_COVERAGE",
    "REFERENCE_RECOGNITION",
    "SUBMISSION_TIMELINESS",
}


def enabled(sub, snapshot, job=None):
    return sub.kind == "annual" and (
        snapshot.get("review_workflow") == "agent"
        or (
            job is not None
            and job.config.get("workflow") == "agent"
            and job.config.get("mode") in (*SEMANTIC_REVIEW_MODES, "disabled")
        )
    )


def agent_job_condition():
    return and_(
        AIJob.config["workflow"].as_string() == "agent",
        AIJob.config["mode"].as_string().in_((*SEMANTIC_REVIEW_MODES, "disabled")),
    )


def current_scope():
    latest = (
        select(AIJob.id)
        .where(AIJob.version_id == Submission.current_version_id)
        .order_by(AIJob.created_at.desc(), AIJob.id.desc())
        .limit(1)
        .correlate(Submission)
        .scalar_subquery()
    )
    return and_(
        Submission.kind == "annual",
        or_(
            select(Version.id)
            .where(
                Version.id == Submission.current_version_id,
                Version.snapshot["review_workflow"].as_string() == "agent",
            )
            .exists(),
            select(AIJob.id).where(AIJob.id == latest, agent_job_condition()).exists(),
        ),
    )


def adjudicator(user, reviewer_id):
    return user.role == "manager" or (user.role == "teacher" and user.id == reviewer_id)


def todo_scope(user):
    """调用方已限制到当前用户的指导范围。"""
    if user.role == "student":
        return True
    dispute = (
        select(AnnualReview.version_id)
        .where(
            AnnualReview.version_id == Submission.current_version_id,
            AnnualReview.disputed.is_(True),
        )
        .exists()
    )
    authorized = True if user.role == "manager" else Submission.reviewer_id == user.id
    return or_(
        ~current_scope(),
        and_(Submission.status == "pending_review", dispute, authorized),
    )


def needs_operations(review, job):
    return not job or (
        job.status in ("failed", "cancelled")
        or job.config.get("mode") not in SEMANTIC_REVIEW_MODES
        or (
            review is None
            and job.status == "succeeded"
            and (not report_complete(job.result or {}) or not issues_from_report(job))
        )
    )


def workflow_state(status, review, job):
    if status != "pending_review":
        return status
    if review and review.disputed:
        return "disputed"
    if needs_operations(review, job):
        return "operations"
    if job.status == "succeeded":
        return "needs_evidence"
    if job.error:
        return "retrying"
    return "reviewing"


def review_job(session, sub, version):
    from .queries import latest_review_job

    review = session.get(AnnualReview, version.id)
    job = (
        session.get(AIJob, review.job_id)
        if review
        else session.scalar(latest_review_job(sub.id, version.id))
    )
    return review, job


def state_for(session, sub):
    version = (
        session.get(Version, sub.current_version_id) if sub.current_version_id else None
    )
    if not version or sub.kind != "annual":
        return None
    review, job = review_job(session, sub, version)
    if not enabled(sub, version.snapshot, job):
        return None
    return workflow_state(sub.status, review, job)


def can_edit(session, sub):
    if sub.status in ("draft", "returned"):
        return True
    return state_for(session, sub) in ("reviewing", "needs_evidence")


def set_issues(review, issues):
    review.issues = issues
    review.disputed = any(issue["state"] == "disputed" for issue in issues)


def _source_evidence(
    check: dict[str, Any], blocks: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    for raw in check.get("evidence", []):
        try:
            item = Evidence.model_validate(raw)
            # 使用审核模块的原文坐标和引文校验，包含同页换行处理。
            validate_evidence(
                [Check.model_validate({**check, "evidence": [raw]})], blocks, exact=True
            )
        except (ValueError, KeyError, TypeError):
            continue
        evidence.append(item.model_dump())
    return evidence


def report_complete(result):
    rules: list[str | None] = [
        check.get("rule_id") for check in result.get("checks", [])
    ]
    return (
        {"ATTACHMENT_READABILITY", "FORM_COMPLETENESS"}.issubset(rules)
        and any(
            rule and rule not in LOCAL_CHECKS and not rule.startswith(RULE_PREFIX)
            for rule in rules
        )
        and len(set(rules)) == len(rules)
    )


def validate_report(result):
    if not report_complete(result):
        raise ValueError("年度审核报告缺少检查项或包含重复检查项")


def issues_from_report(job, previous=()):
    result = job.result or {}
    checks = result.get("checks", [])
    blocks = result.get("blocks", [])
    frozen = job.input_pack["snapshot"]
    references = cast(list[dict[str, Any]], frozen.get("references", []))
    files = {file["id"]: file["sha256"] for file in job.input_pack.get("files", [])}
    clarifications = {
        item["rule_id"]: item for item in job.input_pack.get("clarifications", [])
    }
    issues: dict[str, dict[str, Any]] = {
        issue["id"]: issue
        for issue in previous
        if issue["state"] in ("disputed", "approved", "returned")
    }
    covered = set()
    previous_rules = {issue["id"] for issue in previous}
    seen_rules = set()

    def add(rule_id, explanation, suggestion, evidence=(), *, conflict=False):
        if rule_id in issues:
            return
        clarification = clarifications.get(rule_id, {})
        cited = list(dict.fromkeys(e["file_id"] for e in evidence))
        indicated = clarification.get("file_id")
        if indicated and indicated not in cited:
            cited.append(indicated)
        issues[rule_id] = {
            "id": rule_id,
            "state": "needs_evidence",
            **({"issue_kind": "conflicting_evidence"} if conflict else {}),
            "rule_id": rule_id,
            "explanation": explanation,
            "suggestion": suggestion,
            "evidence": list(evidence),
            "file_ids": cited or list(files),
            "student_note": None
            if clarification.get("carried_issue")
            else clarification.get("statement"),
            "decision": None,
        }

    for check in checks:
        rule = check["rule_id"]
        seen_rules.add(rule)
        if rule == "OCR_TEXT_EXTRACTION":
            continue
        evidence = [e for e in _source_evidence(check, blocks) if e["file_id"] in files]
        conclusion = check["conclusion"]
        semantic = rule not in LOCAL_CHECKS
        clarification = clarifications.get(rule, {})
        conflict = semantic and check.get("issue_kind") == "conflicting_evidence"
        valid = conclusion == "compliant" and not check.get("limitations")
        if conclusion == "not_applicable" and semantic:
            valid = (
                rule not in previous_rules and not clarification
            ) or clarification.get("form_changed", False)
        if semantic and conclusion == "compliant":
            location = clarification.get("file_id")
            valid = (
                valid
                and bool(evidence)
                and len(evidence) == len(check.get("evidence", []))
                and (
                    not location
                    or any(
                        e["file_id"] == location
                        and (
                            clarification.get("page_number") is None
                            or e["page_number"] == clarification["page_number"]
                        )
                        and (
                            clarification.get("paragraph_id") is None
                            or e["paragraph_id"] == clarification["paragraph_id"]
                        )
                        for e in evidence
                    )
                )
            )
            if (
                valid
                and not check.get("issue_kind")
                and isinstance(rule, str)
                and not rule.startswith(RULE_PREFIX)
            ):
                covered.update(e["file_id"] for e in evidence)
        if valid and not check.get("issue_kind"):
            continue
        add(
            rule,
            check["explanation"],
            check.get("suggestion") or "请指出可核验的原文位置，或补充相应材料。",
            evidence,
            conflict=bool(
                conflict
                and clarification
                and not clarification.get("carried_issue")
                and len(evidence) == len(check.get("evidence", []))
                and len({files[e["file_id"]] for e in evidence}) >= 2
                and len({"".join(e["quote"].split()) for e in evidence}) >= 2
            ),
        )

    if "ATTACHMENT_READABILITY" not in seen_rules or result.get("limitations"):
        add(
            "ATTACHMENT_READABILITY",
            "部分原件无法完整核验。",
            "请检查附件是否完整、清晰，必要时上传原件。",
        )
    if "FORM_COMPLETENESS" not in seen_rules:
        add("FORM_COMPLETENESS", "报告缺少必填项核验。", "请核对表单必填内容。")

    # 新版仍需逐项回应明确补证的疑点，避免模型漏项后直接通过。
    for rule in clarifications.keys() - seen_rules:
        if rule not in {
            "REVIEW_EVIDENCE_COVERAGE",
            "REFERENCE_RECOGNITION",
            "SUBMISSION_TIMELINESS",
        }:
            add(rule, "复审未取得该疑点的新结论。", "请继续补充对应原文或提出申诉。")
    if any(ref.get("recognition") != "archived" for ref in references):
        add(
            "REFERENCE_RECOGNITION",
            "报告引用了尚未归档认定的成果。",
            "请使用已归档成果或补充相关证明。",
        )
    if frozen.get("late"):
        add(
            "SUBMISSION_TIMELINESS",
            "提交时间超过任务截止时间。",
            "如需说明逾期情况，可提交申诉。",
        )
    # 同版复审仍需回应之前的疑点，已裁定的证据可用于原件覆盖。
    for issue in previous:
        rule = issue["id"]
        if rule not in issues and rule not in seen_rules and rule not in SYSTEM_ISSUES:
            issues[rule] = issue
        if issue["state"] == "approved":
            covered.update(e["file_id"] for e in issue["evidence"])
    merge_order_issues(issues, references)
    pending = [
        issue
        for issue in issues.values()
        if issue["state"] in ("needs_evidence", "disputed")
    ]
    accounted = {fid for issue in pending for fid in issue["file_ids"]}
    covered_by_decision = (
        issues.get("REVIEW_EVIDENCE_COVERAGE", {}).get("state") == "approved"
    )
    if not covered_by_decision and (not files or files.keys() - covered - accounted):
        add(
            "REVIEW_EVIDENCE_COVERAGE",
            "部分原件缺少可核验的审核依据。",
            "请标出相关原文位置或补传证明。",
        )
    return list(issues.values())


def _reference_hints(job: AIJob | None) -> list[dict[str, Any]]:
    if not job or job.status != "succeeded":
        return []
    result = cast(dict[str, Any] | None, job.result) or {}
    hints: list[dict[str, Any]] = []
    for check in result.get("checks", []):
        if (
            check.get("severity") != "suggestion"
            or check.get("conclusion") != "not_applicable"
            or not check.get("rule_id", "").startswith(RULE_PREFIX)
        ):
            continue
        evidence = _source_evidence(check, result.get("blocks", []))
        if evidence:
            hints.append(
                {
                    "explanation": check["explanation"],
                    "suggestion": check.get("suggestion"),
                    "evidence": evidence,
                }
            )
    return hints


def projection(
    user: User,
    sub: Submission,
    version: Version | None,
    review: AnnualReview | None,
    job: AIJob | None,
) -> dict[str, Any] | None:
    if not version or not enabled(sub, cast(dict[str, Any], version.snapshot), job):
        return None
    state = workflow_state(sub.status, review, job)
    student = user.role == "student" and user.id == sub.student_id
    can_decide = state == "disputed" and adjudicator(user, sub.reviewer_id)
    issues: list[dict[str, Any]] = (
        cast(list[dict[str, Any]], review.issues)
        if review
        else (
            cast(list[dict[str, Any]], issues_from_report(job))
            if job is not None
            and job.status == "succeeded"
            and state == "needs_evidence"
            else []
        )
    )
    student_issues = sub.status == "pending_review" and any(
        i["state"] == "needs_evidence" for i in issues
    )
    visible_issues = (
        issues
        if student
        else (
            [
                issue
                for issue in issues
                if issue["state"] in ("disputed", "approved", "returned")
            ]
            if adjudicator(user, sub.reviewer_id)
            else []
        )
    )
    return {
        "version_id": version.id,
        "job_id": job.id if job else None,
        "state": state,
        "issues": visible_issues,
        "reference_hints": _reference_hints(job) if student else [],
        "attempts": job.attempts if job else 0,
        "can_supplement": student
        and student_issues
        and state in ("needs_evidence", "disputed")
        and job is not None
        and job.status == "succeeded",
        "can_appeal": student
        and student_issues
        and state in ("needs_evidence", "disputed"),
        "can_decide": can_decide,
        "can_edit": student and state in ("reviewing", "needs_evidence", "returned"),
    }


def queue_fields(review: Any) -> dict[str, Any]:
    state = review["state"]
    labels = {
        "reviewing": "系统审核中",
        "needs_evidence": "请补充待核验证据",
        "retrying": "系统正在重试审核",
        "operations": "技术运维正在处理，当前版本已保留",
        "disputed": "争议项待裁定",
        "approved": "审核通过，正在归档",
        "returned": "争议已裁定，需修改材料",
        "archived": "已归档",
    }
    return {
        "institution_required": state == "disputed" and review["can_decide"],
        "student_action_required": state in ("needs_evidence", "returned"),
        "outcome": {
            "state": state,
            "label": labels.get(state, state),
            "issues": sum(
                issue["state"] in ("needs_evidence", "disputed")
                for issue in review["issues"]
            ),
        },
        "annual_review": review,
    }
