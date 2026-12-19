"""Achievement reference rules, option queries, draft exclusions, and submission freezing."""

from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal, NotRequired, TypeVar, cast

from sqlalchemy import case, or_, select, tuple_
from sqlalchemy.orm import Session
from typing_extensions import TypedDict

from ..assessments.archive_verify import scholarship_prefill
from ..db import Archive, AttachmentAnalysis, File, Submission, Task, Version
from .achievement_identity import achievement_key
from .forms import ACHIEVEMENT_KINDS, submission_display_title, validate_iso_date

AchievementKind = Literal[
    "paper",
    "patent",
    "software_copyright",
    "research_project",
    "competition",
    "exchange",
]

ALL_ACHIEVEMENT_KINDS: tuple[AchievementKind, ...] = (
    "paper",
    "patent",
    "software_copyright",
    "research_project",
    "competition",
    "exchange",
)

_YEAR_RANGE_RE = re.compile(r"(?<!\d)(\d{4})\s*(?:[-–—~～/]|至|到)\s*(\d{4})(?!\d)")
_YEAR_RE = re.compile(r"(?<!\d)(\d{4})(?!\d)")

_PAPER_STATUS_DATE_KEY: dict[str, str] = {
    "submitted": "submission_date",
    "accepted": "acceptance_date",
}


class ReferenceRow(TypedDict):
    submission_id: str
    kind: str
    title: str
    version_id: str
    version_number: int
    date: str | None
    pending_reason: NotRequired[str]
    prefill: NotRequired[dict[str, object]]


class ReferenceOptions(TypedDict):
    kinds: list[str]
    start: str | None
    end: str | None
    eligible: list[ReferenceRow]
    corrections: list[ReferenceRow]
    selected_ids: list[str]


class FrozenReference(TypedDict):
    submission_id: str
    kind: str
    version_id: str
    version_number: int
    recognition: Literal["archived", "unverified"]
    form: dict[str, object]


@dataclass(frozen=True)
class ReferenceRule:
    kinds: tuple[AchievementKind, ...]
    start: str | None
    end: str | None
    explicit: bool


class ReferenceValidationError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _parse_iso_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _valid_year(raw: str) -> int | None:
    try:
        validate_iso_date(f"{raw}-01-01", "周期年份")
    except (TypeError, ValueError):
        return None
    return int(raw)


def period_date_range(period: str | None) -> tuple[str | None, str | None]:
    """Infer an inclusive YYYY-MM-DD range from an explicit year or year range in period."""
    if not period:
        return None, None
    for match in _YEAR_RANGE_RE.finditer(period):
        start_year = _valid_year(match.group(1))
        end_year = _valid_year(match.group(2))
        if start_year is not None and end_year is not None and start_year <= end_year:
            return f"{start_year:04d}-01-01", f"{end_year:04d}-12-31"
    years = [
        year
        for match in _YEAR_RE.finditer(period)
        if (year := _valid_year(match.group(1))) is not None
    ]
    if len(years) == 1:
        year = years[0]
        return f"{year:04d}-01-01", f"{year:04d}-12-31"
    return None, None


def _normalize_kinds(raw: Sequence[str]) -> tuple[AchievementKind, ...]:
    kinds: list[AchievementKind] = []
    seen: set[str] = set()
    for item in raw:
        if item not in ALL_ACHIEVEMENT_KINDS:
            raise ValueError("成果引用类型无效")
        if item not in seen:
            seen.add(item)
            kinds.append(item)
    if not kinds:
        raise ValueError("成果引用类型不能为空")
    return tuple(kinds)


def apply_reference_requirements(
    requirements: Mapping[str, object],
    reference_kinds: Sequence[str] | None,
    reference_start: str | None,
    reference_end: str | None,
) -> dict[str, object]:
    """Validate optional task reference rules and return a new requirements dict."""
    if (reference_start is None) != (reference_end is None):
        raise ValueError("成果引用时间范围须同时填写开始日期和结束日期")
    start: str | None = None
    end: str | None = None
    if reference_start is not None and reference_end is not None:
        start = validate_iso_date(reference_start, "成果引用开始日期")
        end = validate_iso_date(reference_end, "成果引用结束日期")
        if start > end:
            raise ValueError("成果引用结束日期不能早于开始日期")
    kinds = _normalize_kinds(reference_kinds) if reference_kinds is not None else None
    updated: dict[str, object] = dict(requirements)
    if kinds is not None:
        updated["reference_kinds"] = list(kinds)
    if start is not None and end is not None:
        updated["reference_start"] = start
        updated["reference_end"] = end
    return updated


def has_explicit_reference_rule(requirements: Mapping[str, object] | None) -> bool:
    """Return True when task requirements explicitly configure reference kinds or dates."""
    if not requirements:
        return False
    return any(
        requirements.get(key) is not None
        for key in ("reference_kinds", "reference_start", "reference_end")
    )


def resolve_reference_rule(
    requirements: Mapping[str, object] | None,
    period: str | None,
) -> ReferenceRule:
    """Resolve effective reference kinds and inclusive date range for a task."""
    explicit = has_explicit_reference_rule(requirements)
    kinds: tuple[AchievementKind, ...] = ALL_ACHIEVEMENT_KINDS
    raw_kinds = requirements.get("reference_kinds") if requirements else None
    str_kinds = [item for item in _as_list(raw_kinds) if isinstance(item, str)]
    if str_kinds:
        kinds = _normalize_kinds(str_kinds)

    raw_start = requirements.get("reference_start") if requirements else None
    raw_end = requirements.get("reference_end") if requirements else None
    start = _parse_iso_date(raw_start)
    end = _parse_iso_date(raw_end)
    if start is not None and end is not None and start <= end:
        return ReferenceRule(kinds=kinds, start=start, end=end, explicit=explicit)

    inferred_start, inferred_end = period_date_range(period)
    return ReferenceRule(
        kinds=kinds,
        start=inferred_start,
        end=inferred_end,
        explicit=explicit,
    )


def _as_dict(raw: object) -> dict[str, object]:
    if not isinstance(raw, dict):
        return {}
    entries = cast(dict[object, object], raw)
    result: dict[str, object] = {}
    for key, value in entries.items():
        if isinstance(key, str):
            result[key] = value
    return result


def _json_attr(row: object, attr: str) -> dict[str, object]:
    return _as_dict(getattr(row, attr, None))


def _as_list(raw: object) -> list[object]:
    if not isinstance(raw, list):
        return []
    return cast(list[object], raw)


def achievement_business_date(kind: str, form: Mapping[str, object]) -> str | None:
    """Extract the canonical YYYY-MM-DD business date from an achievement form snapshot."""
    if kind == "paper":
        status = form.get("publication_status")
        if status == "published":
            return _parse_iso_date(form.get("publication_date"))
        if isinstance(status, str):
            primary_key = _PAPER_STATUS_DATE_KEY.get(status)
            if primary_key:
                parsed = _parse_iso_date(form.get(primary_key))
                if parsed is not None:
                    return parsed
        for key in ("publication_date", "acceptance_date", "submission_date"):
            parsed = _parse_iso_date(form.get(key))
            if parsed is not None:
                return parsed
        return None
    if kind == "patent":
        return _parse_iso_date(form.get("application_date"))
    if kind == "software_copyright":
        return _parse_iso_date(form.get("registration_date"))
    if kind == "research_project":
        for key in ("completion_date", "project_end_date", "project_start_date"):
            parsed = _parse_iso_date(form.get(key))
            if parsed is not None:
                return parsed
        return None
    if kind == "competition":
        return _parse_iso_date(form.get("award_date"))
    if kind == "exchange":
        return _parse_iso_date(form.get("activity_date"))
    return None


_PUBLICATION_LINE = re.compile(
    r"(?:论文)?(?:发表|出版|刊发)(?:日期|时间|年份|年月)|publication date",
    re.IGNORECASE,
)
_PENDING_PUBLICATION = "发表时间待核实。请查看来源，在论文详情中申请更正，补充能确定发表时间是否在任务期内的证明。重新归档后点击“刷新匹配”。"


@dataclass(frozen=True)
class _PublicationPeriod:
    year: int
    first_month: int = 1
    last_month: int = 12
    day: int | None = None

    def label(self) -> str:
        if self.day:
            return date(self.year, self.first_month, self.day).isoformat()
        if self.first_month == 1 and self.last_month == 12:
            return str(self.year)
        start = f"{self.year}-{self.first_month:02d}"
        if self.first_month == self.last_month:
            return start
        return f"{start} 至 {self.year}-{self.last_month:02d}"

    def match(self, rule: ReferenceRule) -> Literal["eligible", "pending", "outside"]:
        if not rule.start or not rule.end:
            return "pending"
        days = monthrange(self.year, self.last_month)[1]
        first = date(self.year, self.first_month, self.day or 1).isoformat()
        last = date(self.year, self.last_month, self.day or days).isoformat()
        if last < rule.start or first > rule.end:
            return "outside"
        if rule.start <= first and last <= rule.end:
            return "eligible"
        return "pending"


_MONTHS: tuple[str, ...] = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)
_JOURNAL_HEADER = re.compile(
    r"[a-z][a-z .&'-]{1,100}\s+([a-z]+)\s*[-–—]\s*([a-z]+)\s+([0-9]{4})"
    r"\s+Vol\.?\s*[1-9][0-9]*\s+No\.?\s*[1-9][0-9]*(?:\s+www\.[a-z0-9.-]+)?(?:\s+[0-9]+)?",
    re.IGNORECASE,
)


def _journal_period(header: str) -> _PublicationPeriod | None:
    match = _JOURNAL_HEADER.fullmatch(header.strip())
    if not match or (year := _valid_year(match[3])) is None:
        return None
    try:
        first = _MONTHS.index(match[1].lower()) + 1
        last = _MONTHS.index(match[2].lower()) + 1
    except ValueError:
        return None
    return _PublicationPeriod(year, first, last) if first < last else None


def _publication_period(raw: str) -> _PublicationPeriod | None:
    text = raw.strip()
    if iso := _parse_iso_date(text):
        exact = date.fromisoformat(iso)
        return _PublicationPeriod(exact.year, exact.month, exact.month, exact.day)
    match = re.fullmatch(r"([0-9]{4})(?:年|年([0-9]{1,2})月|[-./]([0-9]{1,2}))?", text)
    if not match or (year := _valid_year(match[1])) is None:
        return None
    month = match[2] or match[3]
    if month is None:
        return _PublicationPeriod(year)
    if 1 <= int(month) <= 12:
        return _PublicationPeriod(year, int(month), int(month))
    return None


def _archived_publications(
    session: Session, student_id: str, versions: Sequence[Version]
) -> dict[str, _PublicationPeriod | None]:
    owners = {version.submission_id: student_id for version in versions}
    return archived_publications(session, owners, versions)


def archived_publications(
    session: Session, owners: Mapping[str, str], versions: Sequence[Version]
) -> dict[str, _PublicationPeriod | None]:
    fulltexts: set[tuple[str, str]] = set()
    files: set[tuple[str, str, str]] = set()
    proofs: dict[str, list[str]] = {}
    periods: dict[str, _PublicationPeriod | None] = {}
    for version in versions:
        snapshot = _json_attr(version, "snapshot")
        form = _as_dict(snapshot.get("form"))
        if form.get("publication_status") != "published":
            continue
        raw = form.get("publication_date")
        if _parse_iso_date(raw):
            continue
        periods[version.id] = None
        if isinstance(raw, str) and raw.strip():
            periods[version.id] = _publication_period(raw)
            continue
        roles = _as_dict(snapshot.get("file_roles"))
        proofs[version.id] = [
            fid
            for fid in _as_list(snapshot.get("file_ids"))
            if isinstance(fid, str)
            and roles.get(fid)
            in (
                None,
                "publication_proof",
                "article_page",
                "other_proof",
                "paper_fulltext",
            )
        ]

        owner = owners[version.submission_id]
        for fid in proofs[version.id]:
            files.add((version.submission_id, owner, fid))
            if roles.get(fid) == "paper_fulltext":
                fulltexts.add((version.submission_id, fid))

    if not files:
        return periods
    evidence: dict[tuple[str, str], set[_PublicationPeriod | None]] = {}
    blocks = AttachmentAnalysis.blocks
    content = case(
        (tuple_(File.submission_id, File.id).in_(fulltexts), blocks[0]),
        else_=blocks,
    )
    for submission_id, fid, digest, payload in session.execute(
        select(File.submission_id, File.id, File.sha256, content)
        .join(AttachmentAnalysis, AttachmentAnalysis.file_id == File.id)
        .where(
            tuple_(File.submission_id, File.owner_id, File.id).in_(files),
            File.status == "ready",
            AttachmentAnalysis.status == "ready",
        )
    ):
        fulltext = (submission_id, fid) in fulltexts
        values: set[_PublicationPeriod | None] = set()
        for raw_block in [payload] if fulltext else _as_list(payload):
            block = _as_dict(raw_block)
            if (
                block.get("file_id", fid) != fid
                or block.get("sha256", digest) != digest
            ):
                values.add(None)
                break
            text = block.get("text")
            if not isinstance(text, str):
                continue
            if fulltext:
                if block.get("page_number") == 1:
                    issue = _journal_period(text.lstrip().partition("\n")[0])
                    if issue:
                        values.add(issue)
                break
            for line in text.splitlines():
                label, _, value = line.replace("：", ":").partition(":")
                if _PUBLICATION_LINE.fullmatch(label.strip()):
                    values.add(_publication_period(value))
        evidence[submission_id, fid] = values
    for version in versions:
        dates: set[_PublicationPeriod | None] = set()
        for fid in proofs.get(version.id, []):
            dates.update(evidence.get((version.submission_id, fid), {None}))
        if len(dates) == 1 and (period := dates.pop()) is not None:
            periods[version.id] = period
    return periods


def _date_in_range(value: str | None, start: str | None, end: str | None) -> bool:
    if start is None or end is None:
        return True
    return value is not None and start <= value <= end


def _row_sort_key(row: ReferenceRow) -> tuple[int, str]:
    raw_date = row["date"]
    order = -int(raw_date.split()[0].replace("-", "").ljust(8, "0")) if raw_date else 0
    return order, row["submission_id"]


def _draft_string_list(draft: Mapping[str, object], key: str) -> list[str]:
    return list(
        dict.fromkeys(
            item for item in _as_list(draft.get(key)) if isinstance(item, str)
        )
    )


def draft_reference_ids(sub: Submission) -> list[str]:
    """Return deduplicated reference_ids currently stored on a submission draft."""
    return _draft_string_list(_json_attr(sub, "draft"), "reference_ids")


def _task_and_rule(
    session: Session, sub: Submission
) -> tuple[Task | None, ReferenceRule]:
    task = session.get(Task, sub.task_id) if sub.task_id else None
    draft_form = _as_dict(_json_attr(sub, "draft").get("form"))
    raw_period = task.period if task else draft_form.get("period")
    period = raw_period if isinstance(raw_period, str) and raw_period else None
    task_reqs = _json_attr(task, "requirements") if task else None
    rule = resolve_reference_rule(task_reqs, period)
    return task, rule


_Reference = TypeVar("_Reference", ReferenceRow, FrozenReference)
_Priority = tuple[bool, int]
_PAPER_STAGE = {"submitted": 1, "accepted": 2, "published": 3}
_PATENT_STAGE = {"applied": 1, "preliminary": 2, "published": 3, "granted": 4}


def _select_reference(
    selected: dict[str, tuple[_Priority, _Reference]],
    row: _Reference,
    form: Mapping[str, object],
    preferred: set[str] | None = None,
) -> str:
    kind = row["kind"]
    key = achievement_key(kind, form)
    stage = 0
    chosen = False
    if not key or row.get("recognition") == "unverified":
        key = row["submission_id"]
    elif kind == "paper":
        key = f"{key}:{form.get('author_order')}:{form.get('author_identity')}"
        stage = _PAPER_STAGE.get(str(form.get("publication_status")), 0)
        chosen = preferred is not None and row["submission_id"] in preferred
    elif kind == "patent":
        stage = _PATENT_STAGE.get(str(form.get("patent_status")), 0)
    priority = chosen, stage
    if key not in selected or priority > selected[key][0]:
        selected[key] = priority, row
    return key


def _collect_option_rows(
    session: Session,
    student_id: str,
    rule: ReferenceRule,
    task_kind: str,
    preferred_ids: Sequence[str],
) -> tuple[list[ReferenceRow], list[ReferenceRow], dict[str, set[str]]]:
    candidates = list(
        session.scalars(
            select(Submission).where(
                Submission.student_id == student_id,
                Submission.kind.in_(rule.kinds),
                or_(
                    Submission.effective_archive_id.is_not(None),
                    Submission.status == "returned",
                ),
            )
        )
    )
    if not candidates:
        return [], [], {}

    archive_ids = [
        item.effective_archive_id
        for item in candidates
        if item.effective_archive_id is not None
    ]
    archives: dict[str, Archive] = (
        {
            row.id: row
            for row in session.scalars(
                select(Archive).where(Archive.id.in_(archive_ids))
            )
        }
        if archive_ids
        else {}
    )

    version_ids: set[str] = {archive.version_id for archive in archives.values()}
    for item in candidates:
        if item.effective_archive_id is None and item.current_version_id is not None:
            version_ids.add(item.current_version_id)

    versions: dict[str, Version] = (
        {
            row.id: row
            for row in session.scalars(
                select(Version).where(Version.id.in_(version_ids))
            )
        }
        if version_ids
        else {}
    )

    publications = (
        _archived_publications(
            session,
            student_id,
            [
                versions[a.version_id]
                for a in archives.values()
                if a.version_id in versions
            ],
        )
        if "paper" in rule.kinds and rule.start and rule.end
        else {}
    )
    selected: dict[str, tuple[_Priority, ReferenceRow]] = {}
    corrections: list[ReferenceRow] = []
    members: dict[str, set[str]] = {}

    preferred = set(preferred_ids)
    candidates.sort(key=lambda row: (row.id not in preferred, row.created_at, row.id))
    for item in candidates:
        if item.effective_archive_id is not None:
            archive = archives.get(item.effective_archive_id)
            version = versions.get(archive.version_id) if archive else None
            archived = True
        elif item.status == "returned" and item.current_version_id is not None:
            version = versions.get(item.current_version_id)
            archived = False
        else:
            continue

        if version is None:
            continue
        form = _as_dict(_json_attr(version, "snapshot").get("form"))
        business_date = achievement_business_date(item.kind, form)
        pending_reason = None
        if item.kind == "paper" and version.id in publications:
            period = publications[version.id]
            business_date = period.label() if period else None
            match = period.match(rule) if period else "pending"
            if match == "outside":
                continue
            if match == "pending":
                pending_reason = _PENDING_PUBLICATION
        elif (archived or business_date is not None) and not _date_in_range(
            business_date, rule.start, rule.end
        ):
            continue
        row = ReferenceRow(
            submission_id=item.id,
            kind=item.kind,
            title=submission_display_title(item.kind, form),
            version_id=version.id,
            version_number=version.number,
            date=business_date,
        )
        if pending_reason:
            row["pending_reason"] = pending_reason
        if not archived or pending_reason:
            corrections.append(row)
            continue
        if task_kind == "scholarship" and (
            prefill := scholarship_prefill(item.kind, form)
        ):
            row["prefill"] = prefill
        key = _select_reference(selected, row, form, preferred)
        if item.kind == "paper":
            members.setdefault(key, set()).add(item.id)

    eligible = sorted((row for _, row in selected.values()), key=_row_sort_key)
    corrections.sort(key=_row_sort_key)
    groups = {
        row["submission_id"]: members.get(key, {row["submission_id"]})
        for key, (_, row) in selected.items()
    }
    return eligible, corrections, groups


def list_reference_options(session: Session, sub: Submission) -> ReferenceOptions:
    """List eligible archived achievements, pending corrections, and effective selected_ids."""
    _, rule = _task_and_rule(session, sub)
    chosen = draft_reference_ids(sub)
    eligible, corrections, groups = _collect_option_rows(
        session, sub.student_id, rule, sub.kind, chosen
    )
    excluded = set(
        _draft_string_list(_json_attr(sub, "draft"), "excluded_reference_ids")
    )
    selected_ids = [
        row["submission_id"]
        for row in eligible
        if row["submission_id"] in chosen
        or groups[row["submission_id"]].isdisjoint(excluded)
    ]
    return ReferenceOptions(
        kinds=list(rule.kinds),
        start=rule.start,
        end=rule.end,
        eligible=eligible,
        corrections=corrections,
        selected_ids=selected_ids,
    )


def updated_excluded_reference_ids(
    session: Session,
    sub: Submission,
    reference_ids: Sequence[str],
    *,
    explicit_reference_ids: bool,
) -> list[str]:
    """Compute persisted draft exclusions so removed items stay removed while new matches auto-select."""
    prev_excluded = _draft_string_list(
        _json_attr(sub, "draft"), "excluded_reference_ids"
    )
    if not explicit_reference_ids or sub.kind in ACHIEVEMENT_KINDS:
        return prev_excluded
    _, rule = _task_and_rule(session, sub)
    _, _, groups = _collect_option_rows(
        session, sub.student_id, rule, sub.kind, draft_reference_ids(sub)
    )
    kept = set(reference_ids)
    excluded = set(prev_excluded) - kept
    for members in groups.values():
        if members.isdisjoint(kept):
            excluded.update(members)
        else:
            excluded.difference_update(members)
    return sorted(excluded)


def resolve_submission_references(
    session: Session,
    sub: Submission,
    actor_id: str,
    task: Task | None,
    form: Mapping[str, object],
    reference_ids: Sequence[str],
) -> tuple[list[FrozenReference], ReferenceRule]:
    """Validate referenced achievements on submit and freeze snapshot entries with version_number."""
    raw_period = task.period if task else form.get("period")
    period = raw_period if isinstance(raw_period, str) and raw_period else None
    task_reqs = _json_attr(task, "requirements") if task else None
    rule = resolve_reference_rule(task_reqs, period)
    allow_unverified_legacy = sub.kind == "annual" and not rule.explicit

    selected: dict[str, tuple[_Priority, FrozenReference]] = {}
    for ref_id in dict.fromkeys(reference_ids):
        ref = session.get(Submission, ref_id)
        if not ref or ref.student_id != actor_id:
            raise ReferenceValidationError(404, "记录不存在或无权访问")
        if ref.kind not in ACHIEVEMENT_KINDS or not ref.current_version_id:
            raise ReferenceValidationError(422, "只能引用本人已提交的成果")
        if ref.kind not in rule.kinds:
            raise ReferenceValidationError(422, "引用的成果类型不符合任务要求")

        version: Version | None = None
        recognition: Literal["archived", "unverified"]
        if ref.effective_archive_id is not None:
            archive = session.get(Archive, ref.effective_archive_id)
            if archive is None:
                raise ReferenceValidationError(422, "引用的成果归档记录不可用")
            version = session.get(Version, archive.version_id)
            recognition = "archived"
        else:
            if not allow_unverified_legacy:
                raise ReferenceValidationError(422, "只能引用已归档认定的成果")
            version = session.get(Version, ref.current_version_id)
            recognition = "unverified"

        if version is None:
            raise ReferenceValidationError(422, "引用的成果版本不可用")

        ref_form = _as_dict(_json_attr(version, "snapshot").get("form"))
        if recognition == "archived" or rule.explicit:
            ref_date = achievement_business_date(ref.kind, ref_form)
            if (
                rule.start
                and rule.end
                and ref.kind == "paper"
                and ref_form.get("publication_status") == "published"
                and ref_date is None
            ):
                period_value = _archived_publications(session, actor_id, [version]).get(
                    version.id
                )
                match = period_value.match(rule) if period_value else "pending"
                if match == "pending":
                    raise ReferenceValidationError(422, _PENDING_PUBLICATION)
                in_range = match == "eligible"
            else:
                in_range = _date_in_range(ref_date, rule.start, rule.end)
            if not in_range:
                raise ReferenceValidationError(422, "引用的成果日期不在任务时间范围内")

        _select_reference(
            selected,
            FrozenReference(
                submission_id=ref.id,
                kind=ref.kind,
                version_id=version.id,
                version_number=version.number,
                recognition=recognition,
                form=ref_form,
            ),
            ref_form,
        )

    return [row for _, row in selected.values()], rule


def task_requirements_dict(
    task: Task | None, fallback: Mapping[str, object]
) -> dict[str, object]:
    """Return a strictly typed copy of task requirements or fallback defaults."""
    if task is not None:
        return _json_attr(task, "requirements")
    return dict(fallback)
