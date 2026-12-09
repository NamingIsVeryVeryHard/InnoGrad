from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import select

from ..access import authenticated, get_session, scope_ids
from ..db import Archive, Assignment, GrowthEntry, Submission, Task, User, Version
from ..submissions.forms import submission_display_title
from .warnings import warnings_for

router = APIRouter()


DIMENSIONS = [
    ("goals", "年度目标", "研究计划、年度总结与下一阶段安排"),
    ("training", "科研训练", "论文研究与实验训练记录"),
    ("contribution", "课题与贡献", "本人承担的方法、实验和研究贡献"),
    ("education", "教育契合", "研究与教育问题、教学场景的联系"),
    ("exchange", "学术交流", "组会、报告、讲座及交流反思"),
    ("practice", "实践落地", "原型、系统、数据与应用验证"),
]


_ARCHIVE_DIM_FIELDS = {
    ("training", "competition"): "award_level",
    ("contribution", "competition"): "my_role",
    ("training", "paper"): "publication_status",
    ("contribution", "paper"): "contribution",
    ("contribution", "software_copyright"): "development_work",
    ("contribution", "research_project"): "stage_deliverables",
    ("practice", "software_copyright"): "software_name",
    ("practice", "research_project"): "project_name",
}


def _archive_dimension_field(key, source):
    form = source["form"]
    if key == "goals":
        if form.get("plan"):
            return "plan"
        return "summary" if source["kind"] == "annual" else None
    kind = source["kind"]
    if key == "exchange" and kind == "exchange":
        if form.get("participation_mode") in ("attend", "talk", "poster"):
            return (
                "presentation_title"
                if form.get("presentation_title")
                else "activity_name"
            )
        return None
    if key == "practice" and kind == "exchange":
        if form.get("participation_mode") == "practice_task":
            return "practice_task_description"
        return None
    return _ARCHIVE_DIM_FIELDS.get((key, kind))


def serialize_entry(session, row):
    version = (
        session.get(Version, row.source_version_id) if row.source_version_id else None
    )
    sub = session.get(Submission, version.submission_id) if version else None
    archive = (
        session.get(Archive, sub.effective_archive_id)
        if sub and sub.effective_archive_id
        else None
    )
    return dict(
        id=row.id,
        student_id=row.student_id,
        created_by=row.created_by,
        author=session.get(User, row.created_by).name,
        kind=row.kind,
        title=row.title,
        body=row.body,
        period=row.period,
        dimension=row.dimension,
        due_date=row.due_date,
        status=row.status,
        lock_version=row.lock_version,
        created_at=row.created_at,
        updated_at=row.updated_at,
        source=dict(
            submission_id=sub.id,
            version_id=version.id,
            number=version.number,
            field=row.source_field,
            quote=row.source_quote,
            current=bool(archive and archive.version_id == version.id),
        )
        if version
        else None,
    )


def dashboard_data(session, user, student_id, period=None, *, warnings=None):
    entries = [
        serialize_entry(session, e)
        for e in session.scalars(
            select(GrowthEntry)
            .where(GrowthEntry.student_id == student_id)
            .order_by(GrowthEntry.created_at.desc(), GrowthEntry.id)
        )
    ]
    rows = session.execute(
        select(Submission, Archive, Version)
        .join(Archive, Submission.effective_archive_id == Archive.id)
        .join(Version, Archive.version_id == Version.id)
        .where(Submission.student_id == student_id)
    ).all()
    periods = {e["period"] for e in entries}
    periods.update(
        v.snapshot.get("period") for _, _, v in rows if v.snapshot.get("period")
    )
    periods.update(
        session.scalars(
            select(Task.period)
            .join(Assignment)
            .where(Assignment.student_id == student_id)
        )
    )
    selected_entries = [e for e in entries if not period or e["period"] == period]
    selected_rows = [
        r for r in rows if not period or r[2].snapshot.get("period") == period
    ]
    sources = []
    for sub, archive, version in selected_rows:
        sources.append(
            dict(
                submission_id=sub.id,
                archive_id=archive.id,
                version_id=version.id,
                number=version.number,
                kind=sub.kind,
                title=submission_display_title(sub.kind, version.snapshot["form"]),
                form=version.snapshot["form"],
                period=version.snapshot.get("period"),
                archived_at=archive.created_at,
                files=version.snapshot.get("file_ids", []),
                rule_version=version.snapshot["requirements"].get("version"),
            )
        )
    dimensions = []
    for key, label, description in DIMENSIONS:
        evidence = []
        for source in sources:
            form = source["form"]
            field = _archive_dimension_field(key, source)
            if field and form.get(field):
                evidence.append(
                    dict(
                        submission_id=source["submission_id"],
                        version_id=source["version_id"],
                        field=field,
                        quote=form[field],
                        title=source["title"],
                        origin="archive",
                    )
                )
        for entry in selected_entries:
            if (
                entry["dimension"] == key
                and entry["source"]
                and entry["source"]["current"]
            ):
                ref = entry["source"]
                evidence.append(
                    dict(
                        submission_id=ref["submission_id"],
                        version_id=ref["version_id"],
                        field=ref["field"],
                        quote=ref["quote"],
                        title=entry["title"],
                        origin="observation",
                    )
                )
        unique = {(e["version_id"], e["field"], e["quote"]): e for e in evidence}
        dimensions.append(
            dict(
                key=key,
                label=label,
                description=description,
                count=len(unique),
                score=None,
                evidence=list(unique.values()),
                status="有材料依据" if unique else "待关联材料",
            )
        )
    # Counts describe effective records grouped by their real archive month, not inferred ability growth.
    months = {}
    for source in sources:
        month = (
            datetime.fromisoformat(source["archived_at"])
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .strftime("%Y-%m")
        )
        bucket = months.setdefault(
            month,
            {
                "month": month,
                "paper": 0,
                "annual": 0,
                "software_copyright": 0,
                "research_project": 0,
                "competition": 0,
                "exchange": 0,
            },
        )
        bucket[source["kind"]] = bucket.get(source["kind"], 0) + 1
    visible_subs = session.scalars(
        select(Submission).where(Submission.student_id == student_id)
    ).all()
    if user.id != student_id:
        visible_subs = [s for s in visible_subs if s.current_version_id]
    if period:
        task_ids = set(session.scalars(select(Task.id).where(Task.period == period)))

        def in_period(sub):
            if sub.task_id in task_ids:
                return True
            if sub.kind == "annual":
                return False
            archive = (
                session.get(Archive, sub.effective_archive_id)
                if sub.effective_archive_id
                else None
            )
            version = (
                session.get(
                    Version, archive.version_id if archive else sub.current_version_id
                )
                if archive or sub.current_version_id
                else None
            )
            return bool(version and version.snapshot.get("period") == period)

        visible_subs = [s for s in visible_subs if in_period(s)]
    assignments = session.execute(
        select(Task, Assignment)
        .join(Assignment, Assignment.task_id == Task.id)
        .where(Assignment.student_id == student_id)
    ).all()
    if period:
        assignments = [r for r in assignments if r[0].period == period]
    return dict(
        student_id=student_id,
        period=period,
        periods=sorted(periods, reverse=True),
        sources=sources,
        entries=selected_entries,
        dimensions=dimensions,
        coverage=sum(d["count"] > 0 for d in dimensions),
        dimension_count=6,
        trend=sorted(months.values(), key=lambda m: m["month"]),
        counts=dict(
            materials=len(visible_subs),
            archives=len(sources),
            papers=sum(s["kind"] == "paper" for s in sources),
            annual=sum(s["kind"] == "annual" for s in sources),
            software_copyrights=sum(s["kind"] == "software_copyright" for s in sources),
            research_projects=sum(s["kind"] == "research_project" for s in sources),
            competitions=sum(s["kind"] == "competition" for s in sources),
            exchanges=sum(s["kind"] == "exchange" for s in sources),
            pending=sum(s.status == "pending_review" for s in visible_subs),
            returned=sum(s.status == "returned" for s in visible_subs),
            tasks=len(assignments),
        ),
        unassigned_period_count=sum(not v.snapshot.get("period") for _, _, v in rows),
        notice="六类方向用于材料观察，与历史八维初评分及隐性能力量表分开。显示实际来源数量，不计算能力分或排名。",
        warnings=warnings
        if warnings is not None
        else [w for w in warnings_for(session, user) if w["student"] == student_id],
    )


@router.get("/api/v1/growth-overview")
def overview(
    period: str | None = None, user=Depends(authenticated), session=Depends(get_session)
):
    items = []
    by_student = defaultdict(list)
    for warning in warnings_for(session, user):
        by_student[warning["student"]].append(warning)
    for sid in scope_ids(session, user):
        person = session.get(User, sid)
        if not person or person.role != "student":
            continue
        data = dashboard_data(session, user, sid, period, warnings=by_student[sid])
        items.append(
            dict(
                student_id=sid,
                name=person.name,
                counts=data["counts"],
                coverage=data["coverage"],
                dimensions=[
                    dict(key=d["key"], label=d["label"], count=d["count"], score=None)
                    for d in data["dimensions"]
                ],
                warnings=sum(
                    w["status"] in ("open", "tracking") for w in data["warnings"]
                ),
            )
        )
    return {
        "items": items,
        "dimensions": [dict(key=k, label=l) for k, l, _ in DIMENSIONS],
        "notice": "展示授权范围内的材料依据数量，不计算能力均分、排名或把缺失记录填成零分。",
    }
