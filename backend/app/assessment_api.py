"""Scoped student submissions, teacher confirmation and task-local ranking/export."""
from typing import Literal
import csv
import io
import math
from fastapi import Depends, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy import select

from .db import (AssessmentReview, AIJob, Assignment, Decision, Outbox, Submission,
                 Task, User, Version, StudentProfile, uid)
from .policy import relation, can_read
from .workspace import scope_ids
from .assessment_rules import ASSESSMENT_KINDS, SCORE_FIELDS, preview, totals, rounded
from .annual_assessment import DIMENSIONS, js_round


def latest_suggestion(session, sub, version):
    rules = version.snapshot["requirements"]
    base = preview(sub.kind, version.snapshot["form"], rules)
    job = session.scalar(select(AIJob).where(AIJob.version_id == version.id)
                         .order_by(AIJob.created_at.desc(), AIJob.id.desc()).limit(1))
    if job and job.status == "succeeded" and (job.result or {}).get("assessment"):
        base = job.result["assessment"]
    return base, job


def assessment_job_status(job):
    # Older jobs stored processing success even when scoring failed.
    if job.status == "succeeded" and (job.result or {}).get("assessment_error"):
        return "failed"
    return job.status


def final_result(kind, body, rules):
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


def register(app, ctx):
    from .main import Input
    db, auth, get_sub, error, audit, cas, replay, finish = (
        ctx[k] for k in ("db", "authenticated", "get_sub", "error", "audit", "cas", "replay", "finish"))

    class DimensionInput(Input):
        name: str
        information: float = Field(ge=0, le=40, allow_inf_nan=False)
        target: float = Field(ge=0, le=60, allow_inf_nan=False)
        target_status: Literal["达标", "部分达标", "未达标", "待核验", "未体现", "信息不足"] = "待核验"
        basis: str = Field(min_length=1, max_length=2000)
        suggestion: str = Field(default="", max_length=2000)

    class ConfirmInput(Input):
        version_id: str
        expected_lock_version: int = Field(ge=0)
        outcome: Literal["approved", "returned"]
        scores: dict[str, float] = Field(default_factory=dict)
        dimensions: list[DimensionInput] = Field(default_factory=list, max_length=8)
        note: str = Field(min_length=1, max_length=5000)

    @app.get("/api/v1/assessments/schema")
    def schema(user=Depends(auth)):
        from .annual_assessment import PROFILES, PROFILE_NAMES
        return {"scholarship_fields": [{"key": k, "label": v[0], "max": v[1]} for k, v in SCORE_FIELDS.items()],
                "annual_dimensions": DIMENSIONS,
                "profiles": [{"id": k, "name": PROFILE_NAMES[k], "weights": v} for k, v in PROFILES.items()]}

    @app.get("/api/v1/submissions/{ident}/assessment")
    def assessment(ident: str, user=Depends(auth), session=Depends(db)):
        sub = get_sub(session, user, ident)
        if sub.kind not in ASSESSMENT_KINDS:
            error(422, "此材料不属于奖学金或中期考核")
        task = session.get(Task, sub.task_id)
        version = session.get(Version, sub.current_version_id) if sub.current_version_id else None
        result, job = (latest_suggestion(session, sub, version) if version else (None, None))
        reviews = session.scalars(select(AssessmentReview).join(Version)
                                  .where(Version.submission_id == sub.id)
                                  .order_by(AssessmentReview.created_at)).all()
        return {"submission_id": sub.id, "version_id": sub.current_version_id,
                "rules": version.snapshot["requirements"] if version else task.requirements, "suggestion": result,
                "can_review": bool(sub.status == "pending_review" and user.role == "teacher" and sub.reviewer_id == user.id and relation(session, user.id, sub.student_id)),
                "agent": {"id": job.id, "status": assessment_job_status(job), "mode": job.config.get("mode"), "model": job.config.get("model"), "error": job.error,
                          "progress": (job.result or {}).get("progress"),
                          "checks": (job.result or {}).get("checks", []),
                          "parse_warnings": (job.result or {}).get("limitations", []),
                          "ocr_pages": (job.result or {}).get("ocr_pages", []),
                          "assessment_error": (job.result or {}).get("assessment_error")} if job else None,
                "history": [{"version_id": r.version_id, "conclusion": r.conclusion,
                             "result": r.result, "note": r.note, "created_at": r.created_at} for r in reviews]}

    @app.post("/api/v1/submissions/{ident}/assessment")
    def confirm(ident: str, body: ConfirmInput, request: Request, user=Depends(auth), session=Depends(db)):
        sub = get_sub(session, user, ident)
        if sub.kind not in ASSESSMENT_KINDS:
            error(422, "材料类别不支持此评审")
        if user.role != "teacher" or user.id != sub.reviewer_id or not relation(session, user.id, sub.student_id):
            error(403, "只有任务指定且仍有指导权限的复核教师可核定评分")
        old, idem = replay(session, request, user, body.model_dump())
        if old is not None:
            return old
        if sub.current_version_id != body.version_id or sub.status != "pending_review":
            error(409, "版本已变化或已处理，请刷新")
        version = session.get(Version, body.version_id)
        result = {}
        if body.outcome == "approved":
            try:
                result = final_result(sub.kind, body, version.snapshot["requirements"])
            except ValueError as exc:
                error(422, str(exc))
        suggestion, _ = latest_suggestion(session, sub, version)
        result["original_suggestion"] = suggestion
        conclusion = "returned" if body.outcome == "returned" else (
            "scored" if sub.kind == "scholarship" else "passed" if result["total"] >= 60 else "failed")
        review = AssessmentReview(id=uid(), version_id=version.id, reviewer_id=user.id,
                                  conclusion=conclusion, result=result, note=body.note)
        decision = Decision(id=uid(), version_id=version.id, reviewer_id=user.id,
                            outcome=body.outcome, opinion=f"[{conclusion}] {body.note}")
        session.add_all([review, decision])
        cas(session, sub, body.expected_lock_version, status=body.outcome)
        if body.outcome == "approved":
            session.add(Outbox(kind="review.approved", aggregate_id=sub.id,
                              payload={"version_id": version.id, "decision_id": decision.id}))
        audit(session, user, "assessment." + conclusion, version.id)
        return finish(session, idem, {"id": review.id, "conclusion": conclusion,
                                     "result": result, "lock_version": sub.lock_version})

    def task_rows(task_id, user, session):
        task = session.get(Task, task_id)
        if not task or task.requirements.get("kind") not in ASSESSMENT_KINDS:
            error(404, "评审任务不存在")
        allowed = set(scope_ids(session, user))
        assigned = list(session.scalars(select(Assignment.student_id).where(Assignment.task_id == task.id)))
        visible = [sid for sid in assigned if sid in allowed]
        if not visible:
            error(404, "评审任务不在授权范围")
        rows = []
        for sid in visible:
            student = session.get(User, sid)
            profile = session.get(StudentProfile, sid)
            sub = session.scalar(select(Submission).where(Submission.task_id == task.id, Submission.student_id == sid))
            if sub and not can_read(session, user, sub):
                sub = None
            review = session.scalar(select(AssessmentReview).where(AssessmentReview.version_id == sub.current_version_id)) if sub and sub.current_version_id else None
            result = review.result if review and review.conclusion != "returned" else None
            rows.append({"student_id": sid, "name": student.name, "number": profile.number if profile else student.username,
                         "submission_id": sub.id if sub else None, "version_id": sub.current_version_id if sub else None,
                         "status": sub.status if sub else "not_submitted", "conclusion": review.conclusion if review else None,
                         "result": result, "total": result.get("total") if result else None, "rank": None})
        rows.sort(key=lambda r: (r["total"] is None, -(r["total"] or 0), r["number"]))
        if user.role != "student" and task.requirements["kind"] == "scholarship":
            previous, rank = None, 0
            for index, row in enumerate(rows, 1):
                if row["total"] is None:
                    continue
                if row["total"] != previous:
                    rank = index
                row["rank"], previous = rank, row["total"]
        return {"task_id": task.id, "title": task.title, "kind": task.requirements["kind"],
                "rule_version": task.requirements["version"], "rows": rows,
                "scope_note": "仅统计当前账号有权限且教师已核定的本任务结果；未评审不按0分；同分并列。"}

    @app.get("/api/v1/assessment-tasks/{task_id}/results")
    def results(task_id: str, user=Depends(auth), session=Depends(db)):
        return task_rows(task_id, user, session)

    @app.get("/api/v1/assessment-tasks/{task_id}/export")
    def export(task_id: str, user=Depends(auth), session=Depends(db)):
        report = task_rows(task_id, user, session)
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        scholarship = report["kind"] == "scholarship"
        labels = [v[0] for v in SCORE_FIELDS.values()] if scholarship else [f"{n}-{s}" for n in DIMENSIONS for s in ("信息40", "目标60", "分项100", "权重%", "依据", "建议")]
        writer.writerow(["任务", "规则版本", "学号", "姓名", "授权范围内排名", "状态", "结论", *labels, "总分100", "提交版本"])
        def safe(value):
            text = str(value if value is not None else "")
            return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
        for row in report["rows"]:
            result = row["result"] or {}
            details = [result.get("scores", {}).get(k) for k in SCORE_FIELDS] if scholarship else [d.get(k) for name in DIMENSIONS for d in [next((x for x in result.get("dimensions", []) if x["name"] == name), {})] for k in ("information", "target", "score", "weight", "basis", "suggestion")]
            writer.writerow([safe(x) for x in [report["title"], report["rule_version"], row["number"], row["name"], row["rank"], row["status"], row["conclusion"], *details, row["total"], row["version_id"]]])
        audit(session, user, "assessment.export", task_id)
        session.commit()
        return Response("\ufeff" + output.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="assessment-results.csv"'})
