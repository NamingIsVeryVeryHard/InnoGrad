from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import Select, select

from ..access import authenticated, error, get_session, visible_student
from ..db import Archive, Audit, Decision, File, PortraitSnapshot, Submission, Version
from ..submissions.achievement_identity import group_achievements
from .warnings import warnings_for

router = APIRouter()


RULE_VERSION = "archive-facts-1"


FIELDS = {
    "paper": (
        "title",
        "publication_status",
        "submission_date",
        "acceptance_date",
        "publication_date",
        "contribution",
    ),
    "annual": ("summary", "plan"),
    "patent": (
        "title",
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
    "midterm": ("summary", "plan", "grade_stage"),
    "scholarship": ("summary", "research_application", "student_service"),
    "software_copyright": (
        "software_name",
        "version",
        "copyright_holders",
        "development_work",
        "registration_status",
        "registration_number",
        "registration_date",
    ),
    "research_project": (
        "project_name",
        "student_role",
        "role_description",
        "stage_deliverables",
        "completion_date",
        "linked_artifacts",
    ),
    "competition": (
        "competition_name",
        "organizer",
        "award_level",
        "award_date",
        "team_members",
        "team_size",
        "my_role",
        "proof_mode",
        "publicity_url",
        "description",
    ),
    "exchange": (
        "activity_name",
        "activity_date",
        "end_date",
        "participation_mode",
        "location_or_organizer",
        "presentation_title",
        "practice_task_description",
        "participation_summary",
        "reference_url",
    ),
}


def ensure_snapshot(session, archive, sub):
    existing = session.scalar(
        select(PortraitSnapshot).where(PortraitSnapshot.archive_id == archive.id)
    )
    if existing:
        return existing
    version = session.get(Version, archive.version_id)
    decision = session.get(Decision, archive.decision_id)
    if (
        not version
        or version.submission_id != sub.id
        or not decision
        or decision.outcome != "approved"
    ):
        raise ValueError("Portrait requires an approved archive")
    facts = []
    for field in FIELDS[sub.kind]:
        value = version.snapshot["form"].get(field)
        if value:
            facts.append(
                {
                    "field": field,
                    "value": value,
                    "source": {"version_id": version.id, "pointer": "/form/" + field},
                    "verification": "simulated_approved_submission"
                    if version.snapshot.get("simulation")
                    else "agent_approved_submission"
                    if decision.actor_type == "agent"
                    else "human_approved_submission",
                }
            )
    ids = version.snapshot["file_ids"]
    files_by_id = (
        {row.id: row for row in session.scalars(select(File).where(File.id.in_(ids)))}
        if ids
        else {}
    )
    files = [
        {
            "file_id": fid,
            "name": files_by_id[fid].name,
            "sha256": files_by_id[fid].sha256,
        }
        for fid in ids
    ]
    row = PortraitSnapshot(
        archive_id=archive.id,
        rule_version=RULE_VERSION,
        payload={
            "simulation": bool(version.snapshot.get("simulation")),
            "submission_id": sub.id,
            "version_id": version.id,
            "version_number": version.number,
            "kind": sub.kind,
            "period": version.snapshot.get("period"),
            "requirements": version.snapshot["requirements"],
            "decision_id": decision.id,
            "review_actor_type": decision.actor_type,
            "ai_job_id": decision.ai_job_id,
            "reviewed_at": decision.created_at,
            "facts": facts,
            "files": files,
            "inferences": [],
            "ability_assessment": "待评价",
            "limitation": "记录来自审核通过的提交表单，审核主体与报告已留痕；不代表逐字段独立核真，不计算能力分或资格结论。",
        },
    )
    session.add(row)
    session.flush()
    session.add(
        Audit(
            actor_id=decision.reviewer_id,
            action="portrait.snapshot_created",
            object_id=row.id,
        )
    )
    return row


def build_guidance(records):
    """Build the PR20 history/guidance shape from immutable portrait records.

    This deliberately reports evidence and plans only. It does not infer ability
    scores or mark a plan complete without a current annual record.
    """
    ordered = sorted(
        records, key=lambda r: (r.get("period") or "", r.get("archived_at") or "")
    )
    history, goals, reviews = [], [], []
    for record in ordered:
        source = {
            "archive_id": record["archive_id"],
            "version_id": record["version_id"],
        }
        summary = next(
            (f["value"] for f in record.get("facts", []) if f["field"] == "summary"),
            None,
        )
        if summary:
            history.append(
                {"period": record.get("period"), "summary": summary, "source": source}
            )
            previous = goals[-1] if goals else None
            plan = next(
                (f["value"] for f in record.get("facts", []) if f["field"] == "plan"),
                None,
            )
            if plan:
                goal = {
                    "text": plan,
                    "period": record.get("period"),
                    "status": "current",
                    "source": source,
                }
                if previous and previous["text"] == plan:
                    reviews.append(
                        {
                            "goal": plan,
                            "status": "plan_repeated",
                            "prior_period": previous["period"],
                            "source": source,
                        }
                    )
                goals.append(goal)
    current = history[-1] if history else None
    guidance = []
    if current:
        guidance.append(
            {
                "action": "继续记录研究计划的执行结果",
                "why": "当前画像只有材料证据，不能从计划推断完成情况",
                "completion_evidence": "下一份年度报告中的结果、数据或产出",
                "source": current["source"],
            }
        )
    return {
        "schema_version": "pr20-portrait-guidance-1",
        "history": history,
        "current_focus": current,
        "goals": goals,
        "plan_reviews": reviews,
        "guidance": guidance,
        "ability_assessment": "待评价",
        "notice": "建议来自已归档证据与计划记录；未生成能力分数或资格结论。",
    }


def effective_archives(student_id: str) -> Select[Submission, Archive, Version]:
    """Read approved versions newest first so the latest archive represents a group."""
    return (
        select(Submission, Archive, Version)
        .join(Archive, Submission.effective_archive_id == Archive.id)
        .join(Version, Archive.version_id == Version.id)
        .join(Decision, Archive.decision_id == Decision.id)
        .where(
            Submission.student_id == student_id,
            Version.submission_id == Submission.id,
            Decision.version_id == Version.id,
            Decision.outcome == "approved",
        )
        .order_by(Archive.created_at.desc(), Archive.id.desc())
    )


def student_guidance(session, student_id):
    rows = session.execute(
        select(Submission, Archive, PortraitSnapshot)
        .join(Archive, Submission.effective_archive_id == Archive.id)
        .join(PortraitSnapshot, PortraitSnapshot.archive_id == Archive.id)
        .where(Submission.student_id == student_id)
    ).all()
    records = [
        {
            "archive_id": archive.id,
            "archived_at": archive.created_at,
            **snap.payload,
        }
        for _, archive, snap in rows
    ]
    return build_guidance(records)


@router.get("/api/v1/students/{student_id}/portrait")
def portrait(
    student_id: str, user=Depends(authenticated), session=Depends(get_session)
):
    student = visible_student(session, user, student_id)
    if not student:
        error(404, "学生不存在或无权访问")
    rows = session.execute(
        effective_archives(student_id)
        .add_columns(PortraitSnapshot)
        .outerjoin(PortraitSnapshot, PortraitSnapshot.archive_id == Archive.id)
    ).all()
    groups = group_achievements(
        (student_id, sub.kind, version.snapshot.get("form", {}), (sub, archive, snap))
        for sub, archive, version, snap in rows
        if snap
    )
    records = [
        {
            "archive_id": archive.id,
            "archived_at": archive.created_at,
            "snapshot_id": snap.id,
            "rule_version": snap.rule_version,
            **snap.payload,
            "related_submissions": [
                {
                    "submission_id": other.id,
                    "archive_id": source.id,
                    "version_id": source.version_id,
                    "snapshot_id": snapshot.id,
                }
                for other, source, snapshot in group[1:]
            ],
        }
        for group in reversed(groups)
        for _, archive, snap in [group[0]]
    ]
    return JSONResponse(
        {
            "student_id": student_id,
            "student_name": student.name,
            "basis": "current_effective_archives",
            "records": records,
            "pending_snapshot_count": sum(snap is None for _, _, _, snap in rows),
            "counts": {
                "paper_records": sum(r["kind"] == "paper" for r in records),
                "patent_records": sum(r["kind"] == "patent" for r in records),
                "annual_records": sum(r["kind"] == "annual" for r in records),
                "software_copyright_records": sum(
                    r["kind"] == "software_copyright" for r in records
                ),
                "research_project_records": sum(
                    r["kind"] == "research_project" for r in records
                ),
                "competition_records": sum(r["kind"] == "competition" for r in records),
                "exchange_records": sum(r["kind"] == "exchange" for r in records),
            },
            "ability_assessment": "待评价",
            "inferences": [],
            "notice": "同一学生的有效归档按成果标识去重，展示最近一次归档。无法确定为同一成果的申报分别计数。",
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/v1/students/{student_id}/portrait/guidance")
def portrait_guidance(
    student_id: str, user=Depends(authenticated), session=Depends(get_session)
):
    if not visible_student(session, user, student_id):
        error(404, "学生不存在或无权访问")
    guidance = student_guidance(session, student_id)
    guidance["warnings"] = [
        w for w in warnings_for(session, user) if w["student"] == student_id
    ]
    return JSONResponse(
        {"student_id": student_id, **guidance},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/api/v1/students/{student_id}/portrait/compare")
def portrait_compare(
    student_id: str,
    from_period: str,
    to_period: str,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if not visible_student(session, user, student_id):
        error(404, "学生不存在或无权访问")
    guidance = student_guidance(session, student_id)
    by_period = {item["period"]: item for item in guidance["history"]}
    before, after = by_period.get(from_period), by_period.get(to_period)
    if not before or not after:
        raise HTTPException(404, "指定学年没有已归档画像")
    return JSONResponse(
        {
            "student_id": student_id,
            "from": before,
            "to": after,
            "warnings": [
                w for w in warnings_for(session, user) if w["student"] == student_id
            ],
            "changed": before.get("summary") != after.get("summary"),
            "notice": "比较基于两个学年的已归档原文和来源，不代表能力变化或排名。",
        },
        headers={"Cache-Control": "no-store"},
    )
