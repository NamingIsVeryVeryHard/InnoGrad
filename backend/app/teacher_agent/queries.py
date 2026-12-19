"""Authorized teacher queries over submitted versions and effective archives."""

import calendar
import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from itertools import groupby
from operator import attrgetter
from typing import Literal, Protocol, TypedDict, cast, get_args

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased, load_only

from ..access import active_supervision, can_read, relation, scope_ids
from ..db import Submission as SubmissionModel
from ..db import AIJob, Archive, Decision, File, PortraitSnapshot, StudentProfile, Submission, Supervision, User, Version, now
from ..growth.portraits import FIELDS
from ..submissions.achievement_identity import group_achievements
from ..submissions.references import ReferenceRule, archived_publications
from .contract import (
    QueryBasis, QueryFilter, ReviewActorType, ReviewStatusFilter, StudentDegree,
    AchievementQuerySpec, ScholarshipQuerySpec, UNSUPPORTED_DOMAIN_MESSAGE,
    METRIC_CATALOG, PAPER_STATUS_DATE_FIELD, SUBJECT_FIELDS, BreakdownRow, ClarificationPrompt,
    DisambiguationCandidate, EvidenceFile, EvidenceLinks, EvidenceSource, FieldPointer, ForbiddenRoleError,
    MetricCard, Pagination, PaperQuerySpec, PaperRecordItem, PaperTimeRange, PortraitCounts, ResultItem,
    PortraitPaperRecord, QueryPatch, ResourceNotFoundError, ResultEnvelope, ResultSummary, StudentPortraitPanel,
    StudentSummaryItem, TeacherRef, VisibleReviewStatus, year_aliases,
)


_STUDENT_COLUMNS = {
    "student_id": User.id,
    "student_name": User.name,
    "student_number": func.coalesce(StudentProfile.number, User.username),
    "year": func.coalesce(StudentProfile.year, "待补录"),
    "degree": func.coalesce(StudentProfile.degree, "未标注"),
    "major": func.coalesce(StudentProfile.major, "待补录"),
    "direction": func.coalesce(StudentProfile.direction, "待补录"),
    "stage": func.coalesce(StudentProfile.stage, "待补录"),
}
_NOTICE = "同一学生的有效归档按成果标识去重，以最近一次归档为准。不同学生分别计数，缺少可靠标识的申报分别计数。"


def _sql_filter(column, predicate):
    if predicate.operator == "in":
        return column.in_(predicate.value)
    if predicate.operator == "contains":
        return column.contains(predicate.value, autoescape=True)
    return column == predicate.value


def _students(ids, *columns):
    return (select(*columns)
            .outerjoin(StudentProfile, StudentProfile.user_id == User.id)
            .where(User.id.in_(ids)))


@dataclass(frozen=True)
class Student:
    id: str
    name: str
    number: str


def roster(session, student_ids):
    rows = session.execute(_students(student_ids, User.id, User.name, _STUDENT_COLUMNS["student_number"].label("number")))
    return [Student(row.id, row.name, row.number or "") for row in rows]


def _roster(session, ids, filters):
    columns = [column.label(field) for field, column in _STUDENT_COLUMNS.items()]
    query = _students(ids, *columns).where(User.role == "student").order_by(User.name, User.id)
    for predicate in filters:
        if predicate.field == "year":
            values = predicate.value if predicate.operator == "in" else [predicate.value]
            aliases = {alias for value in values for alias in year_aliases(value)}
            query = query.where(_STUDENT_COLUMNS["year"].in_(sorted(aliases)))
        elif predicate.field in _STUDENT_COLUMNS:
            query = query.where(_sql_filter(_STUDENT_COLUMNS[predicate.field], predicate))
    return {row["student_id"]: row for row in session.execute(query).mappings()}


class RosterEntry(TypedDict):
    student_id: str
    student_name: str
    student_number: str
    year: str
    degree: StudentDegree
    major: str
    direction: str
    stage: str


class VersionRow(Protocol):
    Submission: SubmissionModel
    version_id: str
    number: int
    form: dict[str, object] | None
    file_ids: list[str] | None
    simulation: bool | None
    archive_id: str | None
    archived_at: str | None
    decision_id: str | None
    actor_type: ReviewActorType | None
    ai_job_id: str | None
    snapshot_id: str | None


def visible_versions(
    session: Session, user: User, student_ids: Iterable[str], basis: QueryBasis,
    kinds: Sequence[str], review_filter: ReviewStatusFilter | None = None,
) -> Iterator[VersionRow]:
    """Read owned pointer chains. Neither drafts nor referenced submissions are projected."""
    archived = basis == "current_effective_archives"
    query = (select(
        Submission, Version.id.label("version_id"), Version.number, Version.snapshot["form"].label("form"),
        Version.snapshot["file_ids"].label("file_ids"), Version.snapshot["simulation"].as_boolean().label("simulation"),
        Archive.id.label("archive_id"), Archive.created_at.label("archived_at"),
        Decision.id.label("decision_id"), Decision.actor_type, AIJob.id.label("ai_job_id"),
        PortraitSnapshot.id.label("snapshot_id"),
    ).select_from(Submission).options(load_only(Submission.student_id, Submission.kind, Submission.status,
                                               Submission.current_version_id))
      .where(Submission.student_id.in_(student_ids), Submission.kind.in_(kinds),
             Submission.status.in_(get_args(VisibleReviewStatus))))
    if archived:
        current = aliased(Version)
        query = (query.join(current, and_(current.id == Submission.current_version_id,
                                          current.submission_id == Submission.id))
                 .join(Archive, Archive.id == Submission.effective_archive_id)
                 .join(Version, and_(Version.id == Archive.version_id, Version.submission_id == Submission.id))
                 .join(Decision, and_(Decision.id == Archive.decision_id, Decision.version_id == Version.id,
                                      Decision.outcome == "approved")))
    else:
        query = (query.join(Version, and_(Version.id == Submission.current_version_id,
                                          Version.submission_id == Submission.id))
                 .outerjoin(Decision, Decision.version_id == Version.id)
                 .outerjoin(Archive, and_(Archive.id == Submission.effective_archive_id,
                                          Archive.version_id == Version.id, Archive.decision_id == Decision.id,
                                          Decision.outcome == "approved"))
                 .where((Submission.status != "archived") | Archive.id.is_not(None)))
    if review_filter is not None:
        if archived and not matches_filter("archived", review_filter):
            return
        if not archived:
            query = query.where(_sql_filter(Submission.status, review_filter))
    query = (query.outerjoin(AIJob, and_(AIJob.id == Decision.ai_job_id, AIJob.version_id == Version.id,
                                         AIJob.submission_id == Submission.id))
             .outerjoin(PortraitSnapshot, and_(
                 PortraitSnapshot.archive_id == Archive.id,
                 PortraitSnapshot.payload["submission_id"].as_string() == Submission.id,
                 PortraitSnapshot.payload["version_id"].as_string() == Version.id,
                 PortraitSnapshot.payload["decision_id"].as_string() == Decision.id,
             )).order_by(Submission.student_id))
    if archived:
        query = query.order_by(Archive.created_at.desc(), Archive.id.desc())
    else:
        query = query.order_by(Submission.id)
    # Each row already joins a valid current version. The remaining can_read check is per student.
    projected = cast(Iterable[VersionRow], session.execute(query))
    for _, rows in groupby(projected, key=lambda row: row.Submission.student_id):
        first = next(rows)
        if can_read(session, user, first.Submission):
            yield first
            yield from rows


def version_groups(rows: Iterable[VersionRow], basis: QueryBasis) -> list[list[VersionRow]]:
    if basis == "submitted_latest":
        return [[row] for row in rows]
    return group_achievements(
        (row.Submission.student_id, row.Submission.kind, row.form or {}, row) for row in rows
    )


def form_date(value: object) -> str | None:
    if isinstance(value, str) and value:
        try:
            return datetime.strptime(value.strip(), "%Y-%m-%d").date().isoformat()
        except ValueError:
            pass
    return None


@dataclass
class _Paper:
    item: PaperRecordItem
    rows: list[VersionRow]
    month: str | None = None


def _paper(rows: list[VersionRow], student: RosterEntry, basis: QueryBasis) -> _Paper | None:
    row = rows[0]
    form = row.form or {}
    status = form.get("publication_status")
    if status not in PAPER_STATUS_DATE_FIELD:
        return None
    dates = {field: form_date(form.get(field)) for field in PAPER_STATUS_DATE_FIELD.values()}
    text = {field: form[field] if isinstance(form.get(field), str) else ""
            for field in ("title", "journal", "doi", "article_url", "author_identity", "external_article_key", "contribution")}
    authors = form.get("authors")
    author_order = form.get("author_order")
    sub = row.Submission
    item = PaperRecordItem.model_validate(dict(
        **student, **text, **dates, authors=cast(list[object], authors) if isinstance(authors, list) else [],
        author_order=author_order if isinstance(author_order, int) else None,
        publication_status=status, status_date=dates[PAPER_STATUS_DATE_FIELD[status]],
        submission_id=sub.id, version_id=row.version_id, version_number=row.number, archive_id=row.archive_id,
        review_status="archived" if basis == "current_effective_archives" else sub.status,
        review_actor_type=row.actor_type, archived_at=row.archived_at, simulation=bool(row.simulation),
        source_ids=[source.version_id for source in rows], links=EvidenceLinks(portrait_url=f"/api/v1/students/{sub.student_id}/portrait",
                                                        submission_url=f"/api/v1/submissions/{sub.id}"),
    ))
    return _Paper(item, rows)


def matches_filter(value: object, predicate: QueryFilter) -> bool:
    if predicate.operator == "in":
        return isinstance(predicate.value, list) and value in predicate.value
    if predicate.operator == "neq":
        return value != predicate.value
    if predicate.operator == "contains":
        return isinstance(value, str) and isinstance(predicate.value, str) and predicate.value.casefold() in value.casefold()
    return value == predicate.value


def _matches_paper(item: PaperRecordItem, predicates: Sequence[QueryFilter]) -> bool:
    for predicate in predicates:
        value = bool(item.doi) if predicate.field == "has_doi" else getattr(item, predicate.field)
        if not matches_filter(value, predicate):
            return False
    return True


def _papers(session: Session, user: User, roster: dict[str, RosterEntry], spec: PaperQuerySpec) -> list[_Paper]:
    review = next((predicate for predicate in spec.filters if predicate.field == "review_status"), None)
    predicates = [predicate for predicate in spec.filters
                  if predicate.field not in _STUDENT_COLUMNS and predicate.field != "review_status"]
    papers: list[_Paper] = []
    rows = visible_versions(session, user, roster, spec.basis, ["paper"], review)
    for group in version_groups(rows, spec.basis):
        paper = _paper(group, roster[group[0].Submission.student_id], spec.basis)
        if paper and _matches_paper(paper.item, predicates):
            papers.append(paper)
    period = spec.time_range
    if not period:
        return papers

    candidates = {
        paper.item.submission_id: paper.item.student_id
        for paper in papers
        if period.field in ("publication_date", "status_date") and paper.item.archive_id
        and paper.item.publication_status == "published" and not paper.item.publication_date
    }
    publications = {}
    if candidates:
        ids = [paper.item.version_id for paper in papers if paper.item.submission_id in candidates]
        versions = session.scalars(select(Version).where(Version.id.in_(ids))).all()
        publications = archived_publications(session, candidates, versions)
    rule = ReferenceRule(("paper",), period.date_from, period.date_to, explicit=True)
    matched: list[_Paper] = []
    for paper in papers:
        value = getattr(paper.item, period.field)
        if value:
            if not period.date_from <= value[:10] <= period.date_to:
                continue
            paper.month = value[:7]
        else:
            publication = publications.get(paper.item.version_id)
            if not publication or publication.match(rule) != "eligible":
                continue
            if publication.first_month == publication.last_month:
                paper.month = publication.label()[:7]
        matched.append(paper)
    return matched


def _drilldown(subject, filters):
    return QueryPatch.model_validate({
        "operation": "list",
        "group_by": [],
        "page": 1,
        "distinct_subject": subject,
        "include": ["metrics", "items", "sources"],
        "set_filters": [{"field": field, "operator": "eq", "value": value} for field, value in filters.items()],
    })


def _student_count(papers):
    return len({paper.item.student_id for paper in papers})


def _metrics(papers):
    metrics = []
    by_status = defaultdict(list)
    for paper in papers:
        by_status[paper.item.publication_status].append(paper)
    for status in (None, *PAPER_STATUS_DATE_FIELD):
        records = by_status[status] if status else papers
        prefix = f"paper_{status}_" if status else "paper_"
        filters = {"publication_status": status} if status else {}
        for key, count in ((prefix + "record_count", len(records)), (prefix + "student_count", _student_count(records))):
            definition = METRIC_CATALOG[key]
            metrics.append(MetricCard(key=key, label=definition.label, unit=definition.unit, value=count,
                                      subject=definition.subject,
                                      drilldown_patch=_drilldown(definition.subject, filters) if count else None))
    return metrics


def _month_ranges(period: PaperTimeRange) -> Iterator[tuple[str, PaperTimeRange]]:
    start = date.fromisoformat(period.date_from)
    end = date.fromisoformat(period.date_to)
    while start <= end:
        last = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        yield start.isoformat()[:7], period.model_copy(
            update={"date_from": start.isoformat(), "date_to": min(last, end).isoformat()}
        )
        if last >= end:
            break
        start = date.fromordinal(last.toordinal() + 1)


def _breakdown(papers: list[_Paper], spec: PaperQuerySpec) -> list[BreakdownRow]:
    groups: defaultdict[tuple[str, ...], list[_Paper]] = defaultdict(list)
    period = spec.time_range
    months = dict(_month_ranges(period)) if period and "month" in spec.group_by else {}
    if spec.group_by == ["month"]:
        for month in months:
            groups[(month,)] = []
    for paper in papers:
        if "month" in spec.group_by and not paper.month:
            continue
        values: list[str] = []
        for field in spec.group_by:
            if field == "year":
                values.append(year_aliases(paper.item.year)[0])
            elif field == "month" and paper.month:
                values.append(paper.month)
            else:
                values.append(getattr(paper.item, field))
        groups[tuple(values)].append(paper)
    breakdown: list[BreakdownRow] = []
    for labels, records in sorted(groups.items()):
        key: dict[str, str | None] = dict(zip(spec.group_by, labels))
        filters = {field: value for field, value in key.items() if field != "month"}
        patch = _drilldown(spec.distinct_subject, filters) if records else None
        if patch and (month := key.get("month")):
            patch = patch.model_copy(update={"time_range": months[month]})
        breakdown.append(BreakdownRow(group_key=key, label=" / ".join(labels), record_count=len(records),
                                      student_count=_student_count(records), drilldown_patch=patch))
    return breakdown


def _summary(papers: list[_Paper], spec: PaperQuerySpec, data_as_of: str, scope_size: int, recomputed: bool) -> ResultSummary:
    basis_label = "当前有效归档" if spec.basis == "current_effective_archives" else "最新提交版本"
    notice = _NOTICE if spec.basis == "current_effective_archives" else "按每份申报的最新提交版本计数。"
    if "month" in spec.group_by and (unknown := sum(paper.month is None for paper in papers)):
        notice += f"其中 {unknown} 条记录无法确定发表月份，计入总数，未计入各月。"
    return ResultSummary(
        headline=f"{basis_label}中有 {len(papers)} 条符合条件的论文申报记录，涉及 {_student_count(papers)} 名学生。",
        metrics=_metrics(papers) if "metrics" in spec.include else [],
        breakdown=_breakdown(papers, spec) if spec.group_by else [], data_as_of=data_as_of, basis=spec.basis,
        scope_student_count=scope_size, scope_recomputed=recomputed,
        notice=notice,
    )


def _ordered_groups(papers, students, sort) -> list[tuple[str, list[_Paper]]]:
    if students:
        grouped = defaultdict(list)
        for paper in papers:
            grouped[paper.item.student_id].append(paper)
        groups = sorted(grouped.items())
    else:
        groups = sorted((paper.item.submission_id, [paper]) for paper in papers)

    def sort_value(group):
        values = (getattr(paper.item, sort.field) for paper in group[1])
        return max((value for value in values if value is not None), default=None)

    dated, undated = [], []
    for group in groups:
        value = sort_value(group)
        if value is None:
            undated.append(group)
        else:
            dated.append((value, group))
    dated.sort(key=lambda entry: entry[0], reverse=sort.direction == "desc")
    return [group for _, group in dated] + undated


def _student_item(student: RosterEntry, records: list[_Paper]) -> StudentSummaryItem:
    return StudentSummaryItem(
        **student, matched_record_count=len(records),
        status_counts=Counter(record.item.publication_status for record in records),
        latest_status_date=max((record.item.status_date for record in records if record.item.status_date),
                               default=None),
        source_ids=[source_id for record in records for source_id in record.item.source_ids],
        links=EvidenceLinks(portrait_url=f"/api/v1/students/{student['student_id']}/portrait"),
    )


def _page(papers: list[_Paper], spec: PaperQuerySpec, roster: dict[str, RosterEntry]) -> tuple[list[ResultItem], list[_Paper], Pagination]:
    students = spec.distinct_subject != "paper_record" or "students" in spec.include
    groups = _ordered_groups(papers, students, spec.sort)
    if spec.distinct_subject in ("roster", "unmatched_students"):
        matched = {student_id for student_id, _ in groups}
        missing: list[tuple[str, list[_Paper]]] = [(sid, []) for sid in roster if sid not in matched]
        groups = missing if spec.distinct_subject == "unmatched_students" else groups + missing
    start = (spec.page - 1) * spec.page_size
    end = start + spec.page_size
    page_papers: list[_Paper] = []
    items: list[ResultItem] = []
    include_items = bool({"items", "students"}.intersection(spec.include))
    include_papers = include_items or "sources" in spec.include
    for ident, records in groups[start:end]:
        if include_papers:
            page_papers.extend(records)
        if include_items:
            items.append(_student_item(roster[ident], records) if students else records[0].item)
    return items, page_papers, Pagination(page=spec.page, page_size=spec.page_size,
                                         total=len(groups), has_more=end < len(groups))


def evidence_files(
    session: Session, file_ids_by_submission: Mapping[str, Iterable[str]],
) -> dict[tuple[str, str], EvidenceFile]:
    files_by_submission: dict[tuple[str, str], EvidenceFile] = {}
    file_ids = {fid for ids in file_ids_by_submission.values() for fid in ids}
    if file_ids:
        query = (select(File.id, File.submission_id, File.name, File.media_type, File.size, File.sha256)
                 .join(Submission, Submission.id == File.submission_id)
                 .where(File.id.in_(file_ids), File.owner_id == Submission.student_id, File.status == "ready",
                        File.submission_id.in_(file_ids_by_submission)))
        for row in session.execute(query):
            files_by_submission[row.submission_id, row.id] = EvidenceFile(
                file_id=row.id, name=row.name, media_type=row.media_type, size=row.size, sha256=row.sha256,
                download_url=f"/api/v1/files/{row.id}/download",
            )
    return files_by_submission


def _verification(item: VersionRow) -> Literal[
    "submitted_unarchived_version", "simulated_approved_submission",
    "agent_approved_submission", "human_approved_submission",
]:
    if not item.archive_id:
        return "submitted_unarchived_version"
    if item.simulation or item.actor_type == "simulation":
        return "simulated_approved_submission"
    if item.actor_type == "agent":
        return "agent_approved_submission"
    return "human_approved_submission"


def _sources(session: Session, rows: Iterable[VersionRow]) -> dict[str, EvidenceSource]:
    versions = {row.version_id: row for row in rows}
    ids: defaultdict[str, list[str]] = defaultdict(list)
    for row in versions.values():
        ids[row.Submission.id].extend(row.file_ids or ())
    files_by_submission = evidence_files(session, ids)
    sources: dict[str, EvidenceSource] = {}
    for row in versions.values():
        sub = row.Submission
        verification = _verification(row)
        pointers: list[FieldPointer] = []
        kind = "patent" if sub.kind == "patent" else "paper"
        fields = FIELDS[kind]
        if kind == "paper":
            fields = (*fields, "journal", "doi", "article_url", "authors", "author_order", "author_identity", "external_article_key")
        for field in fields:
            value = (row.form or {}).get(field)
            if isinstance(value, str) and value.strip():
                rendered = value
            elif isinstance(value, (list, dict)) and value:
                rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
            else:
                continue
            pointers.append(FieldPointer(field=field, pointer=f"/form/{field}", value=rendered,
                                         verification=verification))
        sources[row.version_id] = EvidenceSource(
            source_id=row.version_id, kind=kind, student_id=sub.student_id, version_id=row.version_id,
            submission_id=sub.id, version_number=row.number, archive_id=row.archive_id,
            snapshot_id=row.snapshot_id, decision_id=row.decision_id, review_actor_type=row.actor_type,
            ai_job_id=row.ai_job_id, archived_at=row.archived_at, simulation=bool(row.simulation), field_pointers=pointers,
            files=[files_by_submission[sub.id, fid] for fid in dict.fromkeys(row.file_ids or ())
                   if (sub.id, fid) in files_by_submission],
            portrait_url=f"/api/v1/students/{sub.student_id}/portrait", submission_url=f"/api/v1/submissions/{sub.id}",
        )
    return sources


def _portrait_records(
    session: Session, user: User, student: RosterEntry,
) -> tuple[list[_Paper], list[list[VersionRow]], int, int]:
    student_id = student["student_id"]
    if not relation(session, user.id, student_id):
        raise ResourceNotFoundError("学生不存在或无权访问")
    papers: list[_Paper] = []
    patents: list[list[VersionRow]] = []
    ready: list[VersionRow] = []
    annual = pending = 0
    for row in visible_versions(session, user, [student_id], "current_effective_archives", ["annual", "paper", "patent"]):
        if not row.snapshot_id:
            pending += 1
        elif row.Submission.kind == "annual":
            annual += 1
        else:
            ready.append(row)
    for group in version_groups(ready, "current_effective_archives"):
        if group[0].Submission.kind == "patent":
            patents.append(group)
            continue
        paper = _paper(group, student, "current_effective_archives")
        if paper:
            papers.append(paper)
    papers.sort(key=attrgetter("item.archived_at", "item.submission_id"))
    return papers, patents, annual, pending


def _portrait(session, student, papers, sources, annual, patent_count: int, pending):
    student_id = student["student_id"]
    timestamp = now()
    teachers = session.execute(
        select(User.id, User.name).join(Supervision, Supervision.teacher_id == User.id)
        .where(Supervision.student_id == student_id, User.role == "teacher", User.enabled == 1,
               active_supervision(timestamp))
        .order_by(User.name, User.id))
    records = []
    for paper in papers:
        source = sources[paper.item.version_id]
        records.append(PortraitPaperRecord(
            **source.model_dump(include=set(PortraitPaperRecord.model_fields)),
            **paper.item.model_dump(include={"title", "publication_status", "status_date", "journal",
                                             "doi", "article_url", "authors", "author_order", "author_identity",
                                             "external_article_key", "contribution"}),
        ))
    return StudentPortraitPanel(**student, teachers=[TeacherRef(id=row.id, name=row.name) for row in teachers],
                                counts=PortraitCounts(paper_records=len(records), patent_records=patent_count, annual_records=annual),
                                pending_snapshot_count=pending, records=records,
                                portrait_url=f"/api/v1/students/{student_id}/portrait", notice=_NOTICE)


def student_clarification(session, subjects):
    candidates = []
    if 0 < len(subjects) <= 50:
        candidates = [
            DisambiguationCandidate(student_id=row["student_id"], student_name=row["student_name"],
                                    year=row["year"], degree=row["degree"], major=row["major"])
            for row in _roster(session, subjects, []).values()
        ]
    return ClarificationPrompt(message="请选择要查询的学生。", student_candidates=candidates)


def query_roster(session: Session, scope: list[str], filters: Sequence[QueryFilter],
                 want_portrait: bool) -> dict[str, RosterEntry]:
    visible_ids = set(scope)
    for predicate in filters:
        if predicate.field != "student_id":
            continue
        requested_ids = set(predicate.value if isinstance(predicate.value, list) else [predicate.value])
        if not requested_ids <= visible_ids:
            raise ResourceNotFoundError("学生不存在或无权访问")
    roster = cast(dict[str, RosterEntry], _roster(session, scope, filters))
    if not roster:
        selectors = [predicate for predicate in filters if predicate.field in SUBJECT_FIELDS]
        if selectors and (want_portrait or not _roster(session, scope, selectors)):
            raise ResourceNotFoundError("学生不存在或无权访问")
    return roster


def _result_evidence(session: Session, user: User, page_papers: list[_Paper], student: RosterEntry | None):
    evidence = [row for paper in page_papers for row in paper.rows]
    if student is None:
        return _sources(session, evidence), None
    papers, patents, annual, pending = _portrait_records(session, user, student)
    evidence.extend(row for paper in papers for row in paper.rows)
    evidence.extend(row for group in patents for row in group)
    sources = _sources(session, evidence)
    return sources, _portrait(session, student, papers, sources, annual, len(patents), pending)


def materialize(session: Session, user: User, spec: PaperQuerySpec | AchievementQuerySpec | ScholarshipQuerySpec, *, run_id: str, data_as_of: str,
                scope_recomputed: bool = False) -> ResultEnvelope:
    if not user or not user.enabled or user.role not in ("teacher", "manager"):
        raise ForbiddenRoleError("仅导师或管理教师可查询学生数据")
    scope = cast(list[str], scope_ids(session, user))
    if isinstance(spec, ScholarshipQuerySpec):
        if spec.source != "applications":
            return ResultEnvelope(status="unsupported_domain", clarification=ClarificationPrompt(
                message=UNSUPPORTED_DOMAIN_MESSAGE))
        from .scholarships import scholarship_result
        return scholarship_result(session, spec, scope, run_id, data_as_of, scope_recomputed)
    if isinstance(spec, AchievementQuerySpec):
        from .achievements import achievement_result
        return achievement_result(session, user, spec, scope, run_id, data_as_of, scope_recomputed)
    want_portrait = spec.operation == "portrait" or "portrait" in spec.include
    roster = query_roster(session, scope, spec.filters, want_portrait)
    if want_portrait and len(roster) != 1:
        return ResultEnvelope(status="clarification_needed", applied_query=spec,
                              clarification=student_clarification(session, roster))
    papers = _papers(session, user, roster, spec)
    summary = _summary(papers, spec, data_as_of, len(scope), scope_recomputed)
    items, page_papers, pagination = _page(papers, spec, roster)
    student = next(iter(roster.values())) if want_portrait else None
    sources, portrait = _result_evidence(session, user, page_papers, student)
    return ResultEnvelope(query_run_id=run_id, applied_query=spec, summary=summary, items=items,
                          pagination=pagination, sources=list(sources.values()), portrait=portrait)
