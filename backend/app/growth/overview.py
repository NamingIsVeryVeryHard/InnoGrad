from collections import Counter, defaultdict
from datetime import datetime
from typing import NotRequired, TypedDict, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import authenticated, get_session, scope_ids
from ..db import Archive, Assignment, GrowthEntry, Submission, Task, User, Version
from ..submissions.achievement_identity import group_achievements
from ..submissions.forms import submission_display_title
from .portraits import effective_archives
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
    ("practice", "patent"): "title",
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


class _Entry(TypedDict):
    plan_id: str | None
    id: str
    student_id: str
    created_by: str
    author: str
    kind: str
    title: str
    body: str
    period: str
    dimension: str | None
    due_date: str | None
    status: str
    lock_version: int
    created_at: str
    updated_at: str
    source: dict[str, object] | None


def serialize_entry(session: Session, row: GrowthEntry) -> _Entry:
    version = (
        session.get(Version, row.source_version_id) if row.source_version_id else None
    )
    sub = session.get(Submission, version.submission_id) if version else None
    archive = (
        session.get(Archive, sub.effective_archive_id)
        if sub and sub.effective_archive_id
        else None
    )
    author = session.get_one(User, row.created_by)
    return _Entry(
        plan_id=row.plan_id,
        id=row.id,
        student_id=row.student_id,
        created_by=row.created_by,
        author=author.name,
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
        if version and sub
        else None,
    )


class _Snapshot(TypedDict):
    form: dict[str, object]
    requirements: dict[str, str]
    period: NotRequired[str | None]
    file_ids: NotRequired[list[str]]


def _snapshot(version: Version) -> _Snapshot:
    return cast(_Snapshot, version.snapshot)


class _ArchiveSource(TypedDict):
    submission_id: str
    archive_id: str
    version_id: str
    number: int
    kind: str
    title: str
    form: dict[str, object]
    period: str | None
    archived_at: str
    files: list[str]
    rule_version: str | None


class _Dimension(TypedDict):
    key: str
    label: str
    description: str
    count: int
    score: None
    evidence: list[dict[str, object]]
    status: str


def _progress_record(source: _ArchiveSource) -> dict[str, object]:
    """Expose only display fields for an authorized, deduplicated archive."""
    record: dict[str, object] = {
        "kind": source["kind"],
        "title": source["title"],
        "submission_id": source["submission_id"],
        "archived_at": source["archived_at"],
    }
    form = source["form"]
    if source["kind"] == "research_project":
        for key in ("project_number", "approving_institution", "stage_deliverables"):
            record[key] = form.get(key)
        artifacts = form.get("linked_artifacts")
        if isinstance(artifacts, list):
            record["artifacts"] = [
                {"name": fields.get("name"), "type": fields.get("artifact_type")}
                for item in cast(list[object], artifacts)
                if isinstance(item, dict)
                for fields in [cast(dict[str, object], item)]
            ]
    return record


class _Dashboard(TypedDict):
    progress: list[dict[str, object]]
    student_id: str
    period: str | None
    periods: list[str]
    sources: list[_ArchiveSource]
    entries: list[_Entry]
    dimensions: list[_Dimension]
    coverage: int
    dimension_count: int
    trend: list[dict[str, str | int]]
    counts: dict[str, int]
    unassigned_period_count: int
    notice: str
    warnings: list[dict[str, object]]


def dashboard_data(
    session: Session,
    user: User,
    student_id: str,
    period: str | None = None,
    *,
    warnings: list[dict[str, object]] | None = None,
) -> _Dashboard:
    entries = [
        serialize_entry(session, e)
        for e in session.scalars(
            select(GrowthEntry)
            .where(GrowthEntry.student_id == student_id)
            .order_by(GrowthEntry.created_at.desc(), GrowthEntry.id)
        )
    ]
    rows = session.execute(effective_archives(student_id)).all()
    periods = {e["period"] for e in entries}
    periods.update(
        session.scalars(
            select(Task.period)
            .join(Assignment)
            .where(Assignment.student_id == student_id)
        )
    )
    selected_entries = [e for e in entries if not period or e["period"] == period]
    sources: list[_ArchiveSource] = []
    for sub, archive, version in rows:
        snapshot = _snapshot(version)
        source_period = snapshot.get("period")
        if source_period:
            periods.add(source_period)
        sources.append(
            _ArchiveSource(
                submission_id=sub.id,
                archive_id=archive.id,
                version_id=version.id,
                number=version.number,
                kind=sub.kind,
                title=submission_display_title(sub.kind, snapshot["form"]),
                form=snapshot["form"],
                period=source_period,
                archived_at=archive.created_at,
                files=snapshot.get("file_ids", []),
                rule_version=snapshot["requirements"].get("version"),
            )
        )
    groups = group_achievements(
        (student_id, source["kind"], source["form"], source) for source in sources
    )
    latest = [group[0] for group in groups]
    achievements = latest
    if period:
        sources = [source for source in sources if source["period"] == period]
        achievements = [source for source in latest if source["period"] == period]
    counts = Counter(source["kind"] for source in achievements)
    representative = {
        source["version_id"]: group[0]["version_id"]
        for group in groups
        for source in group
    }
    dimensions: list[_Dimension] = []
    for key, label, description in DIMENSIONS:
        evidence: list[dict[str, object]] = []
        for source in achievements:
            form = source["form"]
            field = _archive_dimension_field(key, source)
            if field and isinstance(quote := form.get(field), str) and quote:
                evidence.append(
                    dict(
                        submission_id=source["submission_id"],
                        version_id=source["version_id"],
                        field=field,
                        quote=quote,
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
        unique = {
            (
                representative.get(str(e["version_id"]), e["version_id"]),
                e["field"],
                e["quote"],
            ): e
            for e in evidence
        }
        dimensions.append(
            _Dimension(
                key=key,
                label=label,
                description=description,
                count=len(unique),
                score=None,
                evidence=list(unique.values()),
                status="有材料依据" if unique else "待关联材料",
            )
        )
    months = {}
    for source in achievements:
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
                "patent": 0,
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

        def in_period(sub: Submission) -> bool:
            if sub.task_id in task_ids:
                return True
            if sub.kind == "annual":
                return False
            archive = (
                session.get(Archive, sub.effective_archive_id)
                if sub.effective_archive_id
                else None
            )
            version_id = archive.version_id if archive else sub.current_version_id
            version = session.get(Version, version_id) if version_id else None
            return bool(version and _snapshot(version).get("period") == period)

        visible_subs = [s for s in visible_subs if in_period(s)]
    assignments = session.execute(
        select(Task, Assignment)
        .join(Assignment, Assignment.task_id == Task.id)
        .where(Assignment.student_id == student_id)
    ).all()
    if period:
        assignments = [r for r in assignments if r[0].period == period]
    return _Dashboard(
        progress=[
            _progress_record(source)
            for source in achievements
            if source["kind"]
            in (
                "paper",
                "competition",
                "exchange",
                "research_project",
                "patent",
                "software_copyright",
            )
        ],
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
            archives=len(achievements),
            papers=counts["paper"],
            patents=counts["patent"],
            annual=counts["annual"],
            software_copyrights=counts["software_copyright"],
            research_projects=counts["research_project"],
            competitions=counts["competition"],
            exchanges=counts["exchange"],
            pending=sum(s.status == "pending_review" for s in visible_subs),
            returned=sum(s.status == "returned" for s in visible_subs),
            tasks=len(assignments),
        ),
        unassigned_period_count=sum(not source["period"] for source in latest),
        notice="有效归档按学生和成果标识去重，按最近一次归档月份统计。可见材料保留每份申报。",
        warnings=warnings
        if warnings is not None
        else [w for w in warnings_for(session, user) if w["student"] == student_id],
    )


@router.get("/api/v1/growth-overview")
def overview(
    period: str | None = None, user=Depends(authenticated), session=Depends(get_session)
):
    items = []
    by_student: defaultdict[str, list[dict[str, object]]] = defaultdict(list)
    for warning in warnings_for(session, user):
        by_student[warning["student"]].append(warning)
    for sid in scope_ids(session, user):
        person: User | None = session.get(User, sid)
        if not person or person.role != "student":
            continue
        data = dashboard_data(
            session, user, person.id, period, warnings=by_student[sid]
        )
        items.append(
            dict(
                student_id=sid,
                name=person.name,
                counts=data["counts"],
                periods=data["periods"],
                progress=data["progress"],
                followups=[
                    {"title": w["title"], "kind": w["kind"]}
                    for w in data["warnings"]
                    if w["status"] in ("open", "tracking")
                ],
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
