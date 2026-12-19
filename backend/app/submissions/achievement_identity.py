import re
from collections.abc import Iterable, Mapping
from typing import TypeVar

from .forms import DOI_RE, REGISTRATION_NUMBER_RE, compute_canonical_digest

_DOI_PREFIX = re.compile(
    r"^(?:doi\s*[:：]\s*)?(?:https?://(?:dx\.)?doi\.org/)?", re.IGNORECASE
)
_FINGERPRINTS = {
    "paper": "external_article_key",
    "software_copyright": "software_copyright_key",
    "research_project": "research_project_key",
    "competition": "competition_key",
    "exchange": "exchange_key",
}
_ADDITIONAL_IDENTITY_FIELDS = {
    "research_project": ("project_number", "approving_institution"),
    "competition": ("team_members", "description"),
    "exchange": ("location_or_organizer", "reference_url"),
}
_Row = TypeVar("_Row")


def _doi(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().casefold()
    if "://" in text:
        text = text.partition("?")[0].partition("#")[0]
    text = _DOI_PREFIX.sub("", text)
    return text if DOI_RE.fullmatch(text) else None


def achievement_key(kind: str, form: Mapping[str, object]) -> str | None:
    """Return a kind-specific identifier. The caller must scope it to one student."""
    if kind == "paper":
        doi = _doi(form.get("doi"))
        link = _doi(form.get("article_url"))
        if doi and link and doi != link:
            return None
        if doi or link:
            return f"paper:doi:{doi or link}"
    if kind in ("patent", "software_copyright"):
        field = "application_number" if kind == "patent" else "registration_number"
        number = form.get(field)
        if isinstance(number, str) and number.strip():
            number = number.strip().casefold()
            if kind == "software_copyright" and not REGISTRATION_NUMBER_RE.fullmatch(
                number
            ):
                return None
            if not any(char.isdigit() for char in number):
                return None
            return f"{kind}:{field}:{number}"

    field = _FINGERPRINTS.get(kind)
    fingerprint = form.get(field) if field else None
    if not isinstance(fingerprint, str) or not re.fullmatch(
        "[0-9a-f]{64}", fingerprint
    ):
        return None
    extra = _ADDITIONAL_IDENTITY_FIELDS.get(kind, ())
    if extra:
        fingerprint = compute_canonical_digest(
            {"key": fingerprint, **{name: form.get(name) for name in extra}}
        )
    return f"{kind}:fingerprint:{fingerprint}"


def group_achievements(
    rows: Iterable[tuple[str, str, Mapping[str, object], _Row]],
) -> list[list[_Row]]:
    """Group authorized rows in input order, keeping every unidentified row separate."""
    groups: list[list[_Row]] = []
    known: dict[tuple[str, str], list[_Row]] = {}
    for student_id, kind, form, row in rows:
        key = achievement_key(kind, form)
        if key is not None and (student_id, key) in known:
            known[student_id, key].append(row)
            continue
        group = [row]
        groups.append(group)
        if key is not None:
            known[student_id, key] = group
    return groups
