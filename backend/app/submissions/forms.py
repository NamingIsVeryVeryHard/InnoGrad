"""Unified dispatch for achievement and cultivation submission form validation."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import Any, Literal
from urllib.parse import urlparse, urlsplit

from ..assessments import rules as assessment_rules

SubmissionKind = Literal[
    "paper",
    "patent",
    "annual",
    "software_copyright",
    "research_project",
    "competition",
    "exchange",
    "scholarship",
    "midterm",
]
ACHIEVEMENT_KINDS: frozenset[str] = frozenset(
    {
        "paper",
        "patent",
        "software_copyright",
        "research_project",
        "competition",
        "exchange",
    }
)

_PAPER_STATUS_DATE_KEY: dict[str, str] = {
    "submitted": "submission_date",
    "accepted": "acceptance_date",
    "published": "publication_date",
}


def _validate_paper_submit(
    form: dict[str, Any],
    file_ids: list[str],
    _task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    required = ("title", "contribution", "publication_status")
    if find_missing_text_fields(form, required):
        raise ValueError("缺少必填信息：" + "、".join(required))
    canonical = canonicalize_paper_form(form)
    state = form["publication_status"]
    if not isinstance(state, str) or state not in _PAPER_STATUS_DATE_KEY:
        raise ValueError("论文状态无效")
    date_key = _PAPER_STATUS_DATE_KEY[state]
    if state != "published" or date_key in canonical:
        canonical[date_key] = _normalize_date(
            canonical.get(date_key),
            "发表日期" if state == "published" else date_key,
            required=state != "published",
        )
    if not file_ids:
        raise ValueError("至少提供一份证明或报告附件")
    return canonical


def _validate_annual_submit(
    form: dict[str, Any],
    file_ids: list[str],
    task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    extra = (task_requirements or {}).get("required_fields", [])
    required = list(dict.fromkeys(["summary", *extra]))
    if find_missing_text_fields(form, required):
        raise ValueError("缺少必填信息：" + "、".join(required))
    if not file_ids:
        raise ValueError("至少提供一份证明或报告附件")
    return form


def _validate_software_copyright_submit(
    form: dict[str, Any],
    file_ids: list[str],
    _task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    canonical = canonicalize_software_copyright_form(form)
    if canonical["registration_status"] == "registered" and not file_ids:
        raise ValueError("已登记的软件著作权至少提供一份登记证书或证明附件")
    return canonical


def _validate_research_project_submit(
    form: dict[str, Any],
    file_ids: list[str],
    _task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    return canonicalize_research_project_form(form, allowed_file_ids=set(file_ids))


def _validate_competition_submit(
    form: dict[str, Any],
    file_ids: list[str],
    _task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    canonical = canonicalize_competition_form(form)
    has_link = bool(canonical.get("publicity_url"))
    if not file_ids and not has_link:
        raise ValueError(
            "竞赛与获奖申报需上传证书等证明附件，或填写有效的公示链接（至少提供一项）"
        )
    canonical["proof_mode"] = (
        "certificate_and_link"
        if file_ids and has_link
        else "certificate_only"
        if file_ids
        else "link_only"
    )
    return canonical


def _validate_exchange_submit(
    form: dict[str, Any],
    file_ids: list[str],
    _task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    canonical = canonicalize_exchange_form(form)
    if not file_ids:
        raise ValueError("至少提供一份参与证明附件")
    return canonical


def validate_submission_form(
    kind: str,
    form: dict[str, Any],
    file_ids: list[str],
    task_requirements: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and canonicalize a submission form right before freezing a version."""
    definition = _FORMS.get(kind)
    if definition is None:
        raise ValueError("不支持的材料类型")
    return definition.validate(form, file_ids, task_requirements)


def default_requirements_for_kind(kind: str) -> dict[str, Any]:
    """Return frozen default requirements metadata for non-task achievements."""
    definition = _FORMS.get(kind, _FORMS["paper"])
    requirements = dict(definition.requirements)
    if "required_fields" in requirements:
        requirements["required_fields"] = list(requirements["required_fields"])
    return requirements


def missing_required_fields(
    form: dict[str, Any], requirements: dict[str, Any]
) -> list[str]:
    """Check frozen form completeness across all submission kinds for Agent review."""
    kind = requirements.get("kind")
    if kind == "patent":
        missing = find_missing_text_fields(form, _PATENT_TEXT_FIELDS)
        order = form.get("inventor_order")
        if isinstance(order, bool) or not isinstance(order, int) or order < 1:
            missing.append("inventor_order")
        return missing
    if kind == "software_copyright" or "software_name" in form:
        return missing_software_copyright_fields(form)
    if kind == "research_project" or "project_name" in form:
        return missing_research_project_fields(form)
    required = requirements.get("required_fields") or (
        ["title", "contribution", "publication_status"]
        if "title" in form
        else ["summary"]
    )
    return find_missing_text_fields(form, required)


def missing_review_fields(form, requirements, has_files):
    missing = missing_required_fields(form, requirements)
    version = requirements.get("version")
    if version == "patent-1" and not has_files:
        missing.append("proof_attachment")
    elif version == "competition-1":
        members = form.get("team_members")
        if not isinstance(members, list) or not members:
            missing.append("team_members")
        if not has_files and not (
            isinstance(form.get("publicity_url"), str) and form["publicity_url"].strip()
        ):
            missing.append("proof_attachment_or_publicity_url")
    elif version == "exchange-1":
        mode = form.get("participation_mode")
        if mode in ("talk", "poster") and (
            not isinstance(form.get("presentation_title"), str)
            or not form["presentation_title"].strip()
        ):
            missing.append("presentation_title")
        if mode == "practice_task" and (
            not isinstance(form.get("practice_task_description"), str)
            or not form["practice_task_description"].strip()
        ):
            missing.append("practice_task_description")
    return missing


def submission_display_title(kind: str, form: dict[str, Any]) -> str:
    """Return a consistent display title across submission kinds."""
    primary_key, fallback = _FORMS.get(kind, _FORMS["paper"]).title
    title = form.get(primary_key) or form.get("title") or fallback
    return str(title)


DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)
AUTHOR_IDENTITIES = {
    "first_author",
    "co_first_author",
    "corresponding_author",
    "other_author",
}


def _clean_paper_text(value, field, *, max_length=500):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}不能为空")
    value = value.strip()
    if len(value) > max_length:
        raise ValueError(f"{field}过长")
    return value


def _normalize_authors(value):
    """Accept the UI's newline-separated names and the stored structured form."""
    if isinstance(value, str):
        names = [
            part.strip() for part in re.split(r"[\r\n,，、]+", value) if part.strip()
        ]
        authors = [
            {"name": name, "order": index, "is_self": False}
            for index, name in enumerate(names, 1)
        ]
    elif isinstance(value, list):
        authors = []
        for index, author in enumerate(value, 1):
            if not isinstance(author, dict):
                raise ValueError("作者列表格式无效")
            name = _clean_paper_text(author.get("name"), "作者姓名", max_length=200)
            order = author.get("order", index)
            if isinstance(order, bool) or not isinstance(order, int):
                raise ValueError("作者顺序必须是整数")
            authors.append(
                {
                    "name": name,
                    "order": order,
                    "is_self": bool(author.get("is_self", False)),
                }
            )
    else:
        raise ValueError("请填写完整作者列表")
    if not authors or len(authors) > 100:
        raise ValueError("请填写 1 至 100 名作者")
    orders = [author["order"] for author in authors]
    if sorted(orders) != list(range(1, len(authors) + 1)):
        raise ValueError("作者顺序必须从 1 开始且不能重复")
    return sorted(authors, key=lambda author: author["order"])


def _normalize_doi(value):
    if value is None or value == "":
        return ""
    value = _clean_paper_text(value, "DOI", max_length=300)
    if value.lower().startswith("https://doi.org/"):
        value = value[len("https://doi.org/") :]
    if value.lower().startswith("http://doi.org/"):
        value = value[len("http://doi.org/") :]
    if not DOI_RE.fullmatch(value):
        raise ValueError("DOI格式无效，应为 10.xxxx/xxxxx")
    return value


def _normalize_paper_url(value):
    if value is None or value == "":
        return ""
    value = _clean_paper_text(value, "文章链接", max_length=2000)
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("文章链接必须是完整的 http(s) 地址")
    return value


def canonicalize_paper_form(form):
    """Validate new paper metadata while retaining compatibility with old snapshots."""
    if not isinstance(form, dict):
        raise ValueError("论文表单格式无效")
    result = dict(form)
    metadata_keys = {
        "paper_metadata_version",
        "authors",
        "author_order",
        "author_identity",
        "article_url",
    }
    if not metadata_keys.intersection(result):
        return result
    if result.get("paper_metadata_version") not in (None, 2, "2"):
        raise ValueError("论文表单版本无效")

    authors = _normalize_authors(result.get("authors"))
    author_order = result.get("author_order")
    if isinstance(author_order, str) and author_order.strip().isdigit():
        author_order = int(author_order.strip())
    if isinstance(author_order, bool) or not isinstance(author_order, int):
        raise ValueError("请填写本人作者顺序")
    self_authors = [author for author in authors if author["order"] == author_order]
    if len(self_authors) != 1:
        raise ValueError("本人作者顺序不在作者列表中")
    for author in authors:
        author["is_self"] = author["order"] == author_order

    identity = result.get("author_identity")
    if identity not in AUTHOR_IDENTITIES:
        raise ValueError("请选择本人身份")
    if identity == "first_author" and author_order != 1:
        raise ValueError("第一作者的本人顺位应为 1，请核对作者顺序或本人身份")
    doi = _normalize_doi(result.get("doi", ""))
    article_url = _normalize_paper_url(result.get("article_url", ""))
    if not doi and not article_url:
        raise ValueError("DOI或文章链接至少填写一项")

    result.update(
        {
            "paper_metadata_version": 2,
            "authors": authors,
            "author_order": author_order,
            "author_identity": identity,
            "doi": doi,
            "article_url": article_url,
        }
    )
    canonical = {
        "title": str(result.get("title", "")).strip(),
        "authors": [{"name": a["name"], "order": a["order"]} for a in authors],
        "doi": doi.lower(),
        "article_url": article_url,
    }
    result["external_article_key"] = compute_canonical_digest(canonical)
    result["external_article"] = canonical
    return result


COMPETITION_METADATA_VERSION = 1
EXCHANGE_METADATA_VERSION = 1

PARTICIPATION_MODES = ("attend", "talk", "poster", "practice_task")
PARTICIPATION_MODE_LABELS = {
    "attend": "参会",
    "talk": "作报告",
    "poster": "展示海报",
    "practice_task": "承担具体实践任务",
}


def _clean_text(value, field, *, required=True, max_length=500):
    if value is None or (isinstance(value, str) and not value.strip()):
        if not required:
            return ""
        raise ValueError(f"{field}不能为空")
    if not isinstance(value, str):
        raise ValueError(f"{field}格式无效")
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise ValueError(f"{field}过长")
    return cleaned


def _normalize_date(value, field, *, required=True):
    if value is None or (isinstance(value, str) and not value.strip()):
        if not required:
            return ""
        raise ValueError(f"请填写有效的{field}（YYYY-MM-DD）")
    if not isinstance(value, str):
        raise ValueError(f"请填写有效的{field}（YYYY-MM-DD）")
    text = value.strip()
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise ValueError(f"请填写有效的{field}（YYYY-MM-DD）") from exc


def _normalize_url(value, field):
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    cleaned = _clean_text(value, field, max_length=2000)
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{field}必须是完整的 http(s) 地址")
    return cleaned


def _normalize_members(value):
    """Accept newline/comma-separated names, string lists, or structured member dicts."""
    if isinstance(value, str):
        names = [
            part.strip() for part in re.split(r"[\r\n,，、]+", value) if part.strip()
        ]
        members = [
            {"name": name, "order": index} for index, name in enumerate(names, 1)
        ]
    elif isinstance(value, list):
        members = []
        for index, item in enumerate(value, 1):
            if isinstance(item, str):
                name = _clean_text(item, "成员姓名", max_length=200)
                order = index
            elif isinstance(item, dict):
                name = _clean_text(item.get("name"), "成员姓名", max_length=200)
                order = item.get("order", index)
                if isinstance(order, bool) or not isinstance(order, int):
                    raise ValueError("团队成员顺序必须是整数")
                entry = {"name": name, "order": order}
                if "is_self" in item:
                    entry["is_self"] = bool(item["is_self"])
                members.append(entry)
                continue
            else:
                raise ValueError("团队成员格式无效")
            members.append({"name": name, "order": order})
    else:
        raise ValueError("请填写团队成员")
    if not members or len(members) > 100:
        raise ValueError("请填写 1 至 100 名团队成员")
    orders = [member["order"] for member in members]
    if sorted(orders) != list(range(1, len(members) + 1)):
        raise ValueError("团队成员顺序必须从 1 开始且不能重复")
    return sorted(members, key=lambda member: member["order"])


def canonicalize_competition_form(form):
    """Validate and normalize competition award metadata."""
    if not isinstance(form, dict):
        raise ValueError("竞赛表单格式无效")
    if form.get("competition_metadata_version") not in (
        None,
        COMPETITION_METADATA_VERSION,
        str(COMPETITION_METADATA_VERSION),
    ):
        raise ValueError("竞赛表单版本无效")
    result = dict(form)
    raw_name = (
        form.get("competition_name")
        if form.get("competition_name") not in (None, "")
        else form.get("title")
    )
    competition_name = _clean_text(raw_name, "竞赛名称", max_length=300)
    organizer = _clean_text(form.get("organizer"), "主办方", max_length=300)
    award_level = _clean_text(form.get("award_level"), "奖项", max_length=200)
    award_date = _normalize_date(form.get("award_date"), "获奖日期")
    team_members = _normalize_members(form.get("team_members"))
    my_role = _clean_text(form.get("my_role"), "本人角色", max_length=300)
    publicity_url = _normalize_url(form.get("publicity_url", ""), "公示链接")
    description = _clean_text(
        form.get("description", ""), "补充说明", required=False, max_length=2000
    )

    result.update(
        {
            "competition_metadata_version": COMPETITION_METADATA_VERSION,
            "title": competition_name,
            "competition_name": competition_name,
            "organizer": organizer,
            "award_level": award_level,
            "award_date": award_date,
            "team_members": team_members,
            "team_size": len(team_members),
            "is_team": len(team_members) > 1,
            "my_role": my_role,
            "publicity_url": publicity_url,
            "description": description,
            "competition_key": compute_canonical_digest(
                {
                    "competition_name": competition_name,
                    "organizer": organizer,
                    "award_level": award_level,
                    "award_date": award_date,
                    "publicity_url": publicity_url,
                }
            ),
        }
    )
    return result


def canonicalize_exchange_form(form):
    """Validate and normalize academic exchange metadata."""
    if not isinstance(form, dict):
        raise ValueError("学术交流表单格式无效")
    if form.get("exchange_metadata_version") not in (
        None,
        EXCHANGE_METADATA_VERSION,
        str(EXCHANGE_METADATA_VERSION),
    ):
        raise ValueError("学术交流表单版本无效")
    result = dict(form)
    raw_name = (
        form.get("activity_name")
        if form.get("activity_name") not in (None, "")
        else form.get("title")
    )
    activity_name = _clean_text(raw_name, "会议或实践项目名称", max_length=300)
    activity_date = _normalize_date(form.get("activity_date"), "活动日期")
    end_date = _normalize_date(form.get("end_date", ""), "结束日期", required=False)
    if end_date and end_date < activity_date:
        raise ValueError("结束日期不能早于活动日期")

    participation_mode = form.get("participation_mode")
    if participation_mode not in PARTICIPATION_MODES:
        raise ValueError(
            "请选择有效的参与方式（参会、作报告、展示海报或承担具体实践任务）"
        )

    location_or_organizer = _clean_text(
        form.get("location_or_organizer", ""),
        "主办单位或地点",
        required=False,
        max_length=300,
    )
    presentation_label = "报告题目" if participation_mode == "talk" else "海报题目"
    presentation_title = (
        _clean_text(
            form.get("presentation_title", ""),
            presentation_label,
            required=True,
            max_length=300,
        )
        if participation_mode in ("talk", "poster")
        else ""
    )
    practice_task_description = (
        _clean_text(
            form.get("practice_task_description", ""),
            "承担的具体实践任务",
            required=True,
            max_length=2000,
        )
        if participation_mode == "practice_task"
        else ""
    )
    participation_summary = _clean_text(
        form.get("participation_summary", ""),
        "参与说明",
        required=False,
        max_length=2000,
    )
    reference_url = _normalize_url(form.get("reference_url", ""), "活动链接")

    result.update(
        {
            "exchange_metadata_version": EXCHANGE_METADATA_VERSION,
            "title": activity_name,
            "activity_name": activity_name,
            "activity_date": activity_date,
            "end_date": end_date,
            "participation_mode": participation_mode,
            "participation_mode_label": PARTICIPATION_MODE_LABELS[participation_mode],
            "location_or_organizer": location_or_organizer,
            "presentation_title": presentation_title,
            "practice_task_description": practice_task_description,
            "participation_summary": participation_summary,
            "reference_url": reference_url,
            "exchange_key": compute_canonical_digest(
                {
                    "activity_name": activity_name,
                    "activity_date": activity_date,
                    "participation_mode": participation_mode,
                    "presentation_title": presentation_title,
                    "practice_task_description": practice_task_description,
                }
            ),
        }
    )
    return result


SOFTWARE_COPYRIGHT_METADATA_VERSION = 1
MAX_COPYRIGHT_HOLDERS = 50
SOFTWARE_COPYRIGHT_REQUIRED_FIELDS: tuple[str, ...] = (
    "software_name",
    "version",
    "copyright_holders",
    "development_work",
    "registration_status",
)
REGISTRATION_STATUS_LABELS: dict[str, str] = {
    "unregistered": "未登记",
    "applying": "申请登记中",
    "registered": "已登记",
}

_TEXT_REQUIRED_KEYS: tuple[str, ...] = (
    "software_name",
    "version",
    "development_work",
    "registration_status",
)
_REGISTERED_EXTRA_KEYS: tuple[str, ...] = ("registration_number", "registration_date")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,49}$")
REGISTRATION_NUMBER_RE = re.compile(
    r"^[\u4e00-\u9fffA-Za-z0-9][\u4e00-\u9fffA-Za-z0-9\-/._]{3,63}$"
)
_NAME_SPLIT_RE = re.compile(r"[\r\n,，、;；]+")
_SOFTWARE_COPYRIGHT_FIELDS = frozenset(
    {
        "metadata_version",
        "title",
        *SOFTWARE_COPYRIGHT_REQUIRED_FIELDS,
        *_REGISTERED_EXTRA_KEYS,
        "period",
        "software_copyright_key",
    }
)


def _normalize_copyright_holders(value: object) -> list[str]:
    """Accept newline/comma-separated names or a JSON string list and deduplicate."""
    if value is None:
        raise ValueError("请填写著作权人")
    raw_items: list[object]
    if isinstance(value, str):
        raw_items = [
            part.strip() for part in _NAME_SPLIT_RE.split(value) if part.strip()
        ]
    elif isinstance(value, list):
        raw_items = value
    else:
        raise TypeError("著作权人格式无效")
    holders: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        holder = clean_required_text(item, "著作权人", max_length=100)
        if holder not in seen:
            seen.add(holder)
            holders.append(holder)
    if not holders or len(holders) > MAX_COPYRIGHT_HOLDERS:
        raise ValueError(f"著作权人数量须在 1 至 {MAX_COPYRIGHT_HOLDERS} 之间")
    return holders


def _validate_version(value: object) -> str:
    cleaned = clean_required_text(value, "版本号", max_length=50)
    if not VERSION_RE.fullmatch(cleaned):
        raise ValueError("版本号格式无效，仅允许字母、数字及 . _ + -（如 V1.0）")
    return cleaned


def _normalize_registration_details(
    status: str, number_raw: object, date_raw: object
) -> tuple[str, str]:
    """Enforce conditional requirement: number and date are required iff registered."""
    if status == "registered":
        reg_number = clean_required_text(number_raw, "登记号", max_length=64)
        if not REGISTRATION_NUMBER_RE.fullmatch(reg_number):
            raise ValueError("登记号格式无效，请填写 4 至 64 位有效登记号")
        reg_date = validate_iso_date(date_raw, "登记日期")
        return reg_number, reg_date
    extra_number = clean_optional_text(number_raw, "登记号", max_length=64)
    extra_date = clean_optional_text(date_raw, "登记日期", max_length=10)
    if extra_number or extra_date:
        raise ValueError("仅登记状态为已登记时才填写登记号和登记日期")
    return "", ""


def canonicalize_software_copyright_form(form: object) -> dict[str, Any]:
    """Validate and canonicalize a software copyright submission form."""
    data = validate_form_dict(
        form,
        _SOFTWARE_COPYRIGHT_FIELDS,
        SOFTWARE_COPYRIGHT_METADATA_VERSION,
        "软件著作权表单",
    )
    software_name = clean_required_text(data.get("software_name"), "软件全称", 200)
    version = _validate_version(data.get("version"))
    holders = _normalize_copyright_holders(data.get("copyright_holders"))
    development_work = clean_required_text(
        data.get("development_work"), "学生承担的开发工作", 4000
    )
    status = data.get("registration_status")
    if not isinstance(status, str) or status not in REGISTRATION_STATUS_LABELS:
        raise ValueError("请选择有效的登记状态（未登记、申请登记中或已登记）")
    reg_number, reg_date = _normalize_registration_details(
        status, data.get("registration_number"), data.get("registration_date")
    )
    period = clean_optional_text(data.get("period"), "所属学年", 40)
    canonical_key = compute_canonical_digest(
        {
            "software_name": software_name,
            "version": version.lower(),
            "copyright_holders": holders,
            "registration_number": reg_number.lower(),
        }
    )
    result: dict[str, Any] = {
        "metadata_version": SOFTWARE_COPYRIGHT_METADATA_VERSION,
        "title": software_name,
        "software_name": software_name,
        "version": version,
        "copyright_holders": holders,
        "development_work": development_work,
        "registration_status": status,
        "registration_number": reg_number,
        "registration_date": reg_date,
        "software_copyright_key": canonical_key,
    }
    if period:
        result["period"] = period
    return result


def missing_software_copyright_fields(form: dict[str, Any]) -> list[str]:
    """Return missing required field keys for frozen software copyright checks."""
    missing = find_missing_text_fields(form, _TEXT_REQUIRED_KEYS)
    holders = form.get("copyright_holders")
    if not isinstance(holders, list) or not holders:
        missing.append("copyright_holders")
    if form.get("registration_status") == "registered":
        missing.extend(find_missing_text_fields(form, _REGISTERED_EXTRA_KEYS))
    return missing


_PATENT_TEXT_FIELDS = (
    "title",
    "patent_type",
    "application_number",
    "applicant",
    "inventors",
    "application_date",
    "patent_status",
)
_PATENT_REQUIRED_FIELDS = (*_PATENT_TEXT_FIELDS, "inventor_order")
_PATENT_FIELDS = frozenset(
    {
        *_PATENT_REQUIRED_FIELDS,
        "publication_number",
        "publication_date",
        "grant_number",
        "grant_date",
        "period",
    }
)


def _validate_patent_submit(
    form: dict[str, Any],
    file_ids: list[str],
    _task_requirements: dict[str, Any] | None,
) -> dict[str, Any]:
    reject_unknown_fields(form, _PATENT_FIELDS, "专利表单")
    status = form.get("patent_status")
    if status not in ("applied", "preliminary", "published", "granted"):
        raise ValueError("请选择有效的专利状态")
    inventors = clean_required_text(form.get("inventors"), "发明人", 4000)
    names = [part for part in _NAME_SPLIT_RE.split(inventors) if part.strip()]
    order = form.get("inventor_order")
    if (
        isinstance(order, bool)
        or not isinstance(order, int)
        or not 1 <= order <= len(names)
    ):
        raise ValueError("本人位次须为发明人名单中的有效顺序")
    application_date = validate_iso_date(form.get("application_date"), "申请日期")
    result: dict[str, Any] = {
        "title": clean_required_text(form.get("title"), "专利名称", 500),
        "patent_type": clean_required_text(form.get("patent_type"), "专利类型", 100),
        "application_number": clean_required_text(
            form.get("application_number"), "申请号", 100
        ),
        "applicant": clean_required_text(form.get("applicant"), "申请人", 500),
        "inventors": inventors,
        "inventor_order": order,
        "application_date": application_date,
        "patent_status": status,
    }
    for key, label, limit in (
        ("publication_number", "公开号", 100),
        ("grant_number", "授权公告号", 100),
        ("period", "所属学年", 40),
    ):
        value = clean_optional_text(form.get(key), label, limit)
        if value:
            result[key] = value
    for key, label in (("publication_date", "公开日期"), ("grant_date", "授权日期")):
        value = clean_optional_text(form.get(key), label, 10)
        if value:
            result[key] = validate_iso_date(value, label)
            if result[key] < application_date:
                raise ValueError(f"{label}不能早于申请日期")
    if (
        status == "published"
        or "publication_number" in result
        or "publication_date" in result
    ):
        if "publication_number" not in result:
            raise ValueError("请填写公开号")
        if "publication_date" not in result:
            raise ValueError("请填写公开日期")
    if status == "granted":
        if "grant_number" not in result:
            raise ValueError("请填写授权公告号")
        if "grant_date" not in result:
            raise ValueError("请填写授权日期")
    if (
        "publication_date" in result
        and "grant_date" in result
        and result["grant_date"] < result["publication_date"]
    ):
        raise ValueError("授权日期不能早于公开日期")
    if not file_ids:
        raise ValueError("至少提供一份专利证明附件")
    return result


RESEARCH_PROJECT_METADATA_VERSION = 1
MAX_LINKED_ARTIFACTS = 20
RESEARCH_PROJECT_REQUIRED_FIELDS: tuple[str, ...] = (
    "project_name",
    "student_role",
    "stage_deliverables",
    "completion_date",
)

STUDENT_ROLE_LABELS: dict[str, str] = {
    "lead": "项目/子课题负责人",
    "core_member": "核心成员",
    "participant": "参与成员",
    "other": "其他",
}

ARTIFACT_TYPE_LABELS: dict[str, str] = {
    "experiment_report": "实验报告",
    "dataset": "数据集",
    "code": "代码",
    "prototype": "原型",
}

_RESEARCH_PROJECT_FIELDS = frozenset(
    {
        "metadata_version",
        "title",
        *RESEARCH_PROJECT_REQUIRED_FIELDS,
        "project_number",
        "approving_institution",
        "project_start_date",
        "project_end_date",
        "role_description",
        "linked_artifacts",
        "period",
        "research_project_key",
    }
)
_ALLOWED_ARTIFACT_FIELDS = frozenset(
    {"artifact_type", "name", "url", "file_id", "description"}
)


def _normalize_role(role_raw: object, detail_raw: object) -> tuple[str, str]:
    if not isinstance(role_raw, str) or role_raw not in STUDENT_ROLE_LABELS:
        raise ValueError("请选择有效的学生本人角色")
    if role_raw == "other":
        detail = clean_required_text(detail_raw, "其他角色说明", 100)
    else:
        detail = clean_optional_text(detail_raw, "角色补充说明", 100)
    return role_raw, detail


def _normalize_artifact(
    item: object, allowed_file_ids: set[str] | None
) -> dict[str, str]:
    """Validate one optional linked artifact (experiment report, dataset, code, prototype)."""
    if not isinstance(item, dict):
        raise TypeError("关联材料条目格式无效")
    reject_unknown_fields(item, _ALLOWED_ARTIFACT_FIELDS, "关联材料")
    artifact_type = item.get("artifact_type")
    if not isinstance(artifact_type, str) or artifact_type not in ARTIFACT_TYPE_LABELS:
        raise ValueError("关联材料类型必须是实验报告、数据集、代码或原型")
    name = clean_required_text(item.get("name"), "关联材料名称", 200)
    url = validate_http_url(item.get("url"), "关联材料链接")
    file_id = clean_optional_text(item.get("file_id"), "关联附件 ID", 64)
    if file_id and allowed_file_ids is not None and file_id not in allowed_file_ids:
        raise ValueError("关联附件必须属于本次提交已上传的文件")
    description = clean_optional_text(item.get("description"), "关联材料说明", 500)
    return {
        "artifact_type": artifact_type,
        "name": name,
        "url": url,
        "file_id": file_id,
        "description": description,
    }


def _normalize_artifacts(
    raw: object, allowed_file_ids: set[str] | None
) -> list[dict[str, str]]:
    """Linked artifacts are explicitly optional per Issue #26."""
    if raw is None or raw == "":
        return []
    if not isinstance(raw, list):
        raise TypeError("关联材料列表格式无效")
    if len(raw) > MAX_LINKED_ARTIFACTS:
        raise ValueError(f"单次最多关联 {MAX_LINKED_ARTIFACTS} 项材料")
    return [_normalize_artifact(item, allowed_file_ids) for item in raw]


def canonicalize_research_project_form(
    form: object, allowed_file_ids: set[str] | None = None
) -> dict[str, Any]:
    """Validate and canonicalize a research project stage achievement form."""
    data = validate_form_dict(
        form,
        _RESEARCH_PROJECT_FIELDS,
        RESEARCH_PROJECT_METADATA_VERSION,
        "科研项目阶段成果表单",
    )
    project_name = clean_required_text(data.get("project_name"), "项目或课题名称", 200)
    student_role, role_description = _normalize_role(
        data.get("student_role"), data.get("role_description")
    )
    deliverables = clean_required_text(
        data.get("stage_deliverables"), "本阶段完成的具体事项", 4000
    )
    completion_date = validate_iso_date(data.get("completion_date"), "完成时间")
    artifacts = _normalize_artifacts(data.get("linked_artifacts"), allowed_file_ids)
    period = clean_optional_text(data.get("period"), "所属学年", 40)
    canonical_key = compute_canonical_digest(
        {
            "project_name": project_name,
            "student_role": student_role,
            "completion_date": completion_date,
            "stage_deliverables": deliverables,
        }
    )
    result: dict[str, Any] = {
        "metadata_version": RESEARCH_PROJECT_METADATA_VERSION,
        "title": project_name,
        "project_name": project_name,
        "student_role": student_role,
        "role_description": role_description,
        "stage_deliverables": deliverables,
        "completion_date": completion_date,
        "linked_artifacts": artifacts,
        "research_project_key": canonical_key,
    }
    for key, label, limit in (
        ("project_number", "项目编号", 100),
        ("approving_institution", "批准机构", 200),
    ):
        value = clean_optional_text(data.get(key), label, limit)
        if value:
            result[key] = value
    for key, label in (
        ("project_start_date", "项目开始日期"),
        ("project_end_date", "项目结束日期"),
    ):
        value = clean_optional_text(data.get(key), label, 10)
        if value:
            result[key] = validate_iso_date(value, label)
    start = result.get("project_start_date")
    end = result.get("project_end_date")
    if start and end and end < start:
        raise ValueError("项目结束日期不能早于项目开始日期")
    if period:
        result["period"] = period
    return result


def missing_research_project_fields(form: dict[str, Any]) -> list[str]:
    """Return missing required field keys for frozen research project checks."""
    missing = find_missing_text_fields(form, RESEARCH_PROJECT_REQUIRED_FIELDS)
    if form.get("student_role") == "other":
        missing.extend(find_missing_text_fields(form, ("role_description",)))
    return missing


PaperAttachmentRole = Literal[
    "paper_fulltext",
    "submission_proof",
    "author_order_proof",
    "acceptance_proof",
    "publication_proof",
    "article_page",
    "contribution_proof",
    "other_proof",
]

SoftwareCopyrightAttachmentRole = Literal[
    "copyright_certificate",
    "registration_application",
    "source_code_doc",
    "development_proof",
    "other_proof",
]

ResearchProjectAttachmentRole = Literal[
    "experiment_report",
    "dataset_doc",
    "code_artifact",
    "prototype_doc",
    "project_proof",
    "other_proof",
]

AttachmentRole = Literal[
    "patent_application",
    "patent_publication",
    "patent_certificate",
    "paper_fulltext",
    "submission_proof",
    "author_order_proof",
    "acceptance_proof",
    "publication_proof",
    "article_page",
    "contribution_proof",
    "copyright_certificate",
    "registration_application",
    "source_code_doc",
    "development_proof",
    "experiment_report",
    "dataset_doc",
    "code_artifact",
    "prototype_doc",
    "project_proof",
    "award_certificate",
    "publicity_proof",
    "team_role_proof",
    "attendance_proof",
    "presentation_proof",
    "poster_proof",
    "practice_task_proof",
    "other_proof",
]

PAPER_ATTACHMENT_ROLE_LABELS: dict[str, str] = {
    "paper_fulltext": "论文全文",
    "submission_proof": "投稿证明",
    "author_order_proof": "作者顺位证明",
    "acceptance_proof": "录用证明",
    "publication_proof": "发表证明",
    "article_page": "文章页面或 DOI 证明",
    "contribution_proof": "本人贡献证明",
    "other_proof": "其他证明材料",
}

PATENT_ATTACHMENT_ROLE_LABELS: dict[str, str] = {
    "patent_application": "专利申请或受理证明",
    "patent_publication": "专利公开文件",
    "patent_certificate": "专利证书或授权证明",
    "other_proof": "其他证明材料",
}

SOFTWARE_COPYRIGHT_ATTACHMENT_ROLE_LABELS: dict[str, str] = {
    "copyright_certificate": "软件著作权登记证书",
    "registration_application": "登记申请或受理证明",
    "source_code_doc": "源代码或设计说明书",
    "development_proof": "个人开发工作证明",
    "other_proof": "其他证明材料",
}

RESEARCH_PROJECT_ATTACHMENT_ROLE_LABELS: dict[str, str] = {
    "experiment_report": "实验报告",
    "dataset_doc": "数据集说明或清单",
    "code_artifact": "代码文档或仓库说明",
    "prototype_doc": "原型设计或演示材料",
    "project_proof": "项目参与或结题证明",
    "other_proof": "其他证明材料",
}

COMPETITION_ATTACHMENT_ROLE_LABELS = {
    "award_certificate": "获奖证书",
    "publicity_proof": "公示页面或获奖名单证明",
    "team_role_proof": "团队成员与本人角色证明",
    "other_proof": "其他证明材料",
}

EXCHANGE_ATTACHMENT_ROLE_LABELS = {
    "attendance_proof": "参会证明 / 邀请函",
    "presentation_proof": "作报告证明 / 议程 / PPT",
    "poster_proof": "海报展示证明 / 海报原件",
    "practice_task_proof": "实践任务证明 / 结项或考核材料",
    "other_proof": "其他证明材料",
}


ATTACHMENT_ROLE_LABELS: dict[str, str] = {
    **PAPER_ATTACHMENT_ROLE_LABELS,
    **PATENT_ATTACHMENT_ROLE_LABELS,
    **SOFTWARE_COPYRIGHT_ATTACHMENT_ROLE_LABELS,
    **RESEARCH_PROJECT_ATTACHMENT_ROLE_LABELS,
    **COMPETITION_ATTACHMENT_ROLE_LABELS,
    **EXCHANGE_ATTACHMENT_ROLE_LABELS,
}


@dataclass(frozen=True)
class _SubmissionForm:
    title: tuple[str, str]
    roles: dict[str, str]
    validate: Callable[
        [dict[str, Any], list[str], dict[str, Any] | None], dict[str, Any]
    ]
    requirements: dict[str, Any]


_PAPER_REQUIREMENTS = {"version": "paper-1", "review_policy": "manual_all"}
_FORMS = {
    "paper": _SubmissionForm(
        ("title", "论文成果"),
        PAPER_ATTACHMENT_ROLE_LABELS,
        _validate_paper_submit,
        _PAPER_REQUIREMENTS,
    ),
    **{
        kind: _SubmissionForm(
            ("title", title),
            PAPER_ATTACHMENT_ROLE_LABELS,
            partial(assessment_rules.validate_form, kind),
            assessment_rules.requirements(kind),
        )
        for kind, title in (("scholarship", "奖学金申报"), ("midterm", "中期考核"))
    },
    "annual": _SubmissionForm(
        ("title", "年度培养报告"),
        PAPER_ATTACHMENT_ROLE_LABELS,
        _validate_annual_submit,
        _PAPER_REQUIREMENTS,
    ),
    "patent": _SubmissionForm(
        ("title", "专利"),
        PATENT_ATTACHMENT_ROLE_LABELS,
        _validate_patent_submit,
        {
            "version": "patent-1",
            "kind": "patent",
            "required_fields": _PATENT_REQUIRED_FIELDS,
            "attachment_required": True,
            "review_policy": "manual_all",
        },
    ),
    "software_copyright": _SubmissionForm(
        ("software_name", "软件著作权"),
        SOFTWARE_COPYRIGHT_ATTACHMENT_ROLE_LABELS,
        _validate_software_copyright_submit,
        {
            "version": "software-copyright-1",
            "kind": "software_copyright",
            "required_fields": SOFTWARE_COPYRIGHT_REQUIRED_FIELDS,
            "review_policy": "manual_all",
        },
    ),
    "research_project": _SubmissionForm(
        ("project_name", "科研项目阶段成果"),
        RESEARCH_PROJECT_ATTACHMENT_ROLE_LABELS,
        _validate_research_project_submit,
        {
            "version": "research-project-1",
            "kind": "research_project",
            "required_fields": RESEARCH_PROJECT_REQUIRED_FIELDS,
            "attachment_required": False,
            "review_policy": "manual_all",
        },
    ),
    "competition": _SubmissionForm(
        ("competition_name", "竞赛与获奖"),
        COMPETITION_ATTACHMENT_ROLE_LABELS,
        _validate_competition_submit,
        {
            "version": "competition-1",
            "kind": "competition",
            "required_fields": (
                "competition_name",
                "organizer",
                "award_level",
                "award_date",
                "my_role",
            ),
            "review_policy": "manual_all",
        },
    ),
    "exchange": _SubmissionForm(
        ("activity_name", "学术交流"),
        EXCHANGE_ATTACHMENT_ROLE_LABELS,
        _validate_exchange_submit,
        {
            "version": "exchange-1",
            "kind": "exchange",
            "required_fields": ("activity_name", "activity_date", "participation_mode"),
            "review_policy": "manual_all",
        },
    ),
}


def allowed_roles_for_kind(kind: str) -> dict[str, str]:
    """Return the allowed attachment role dictionary for a submission kind."""
    return _FORMS.get(kind, _FORMS["paper"]).roles


def normalize_file_roles(
    file_ids: list[str] | None,
    roles: dict[str, str] | None,
    *,
    kind: str = "paper",
    default: str = "other_proof",
) -> dict[str, str]:
    """Validate and keep roles only for files attached to the current submission."""
    ids = list(dict.fromkeys(file_ids or []))
    provided = roles or {}
    if set(provided) - set(ids):
        raise ValueError("材料类型只能设置给本次提交的附件")
    allowed = allowed_roles_for_kind(kind)
    normalized: dict[str, str] = {}
    for file_id in ids:
        role = provided.get(file_id, default)
        if role not in allowed:
            raise ValueError("附件材料类型无效")
        normalized[file_id] = role
    return normalized


_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MIN_YEAR = 1970
_MAX_YEAR = 2100


def _ensure_no_control_chars(value: str, label: str) -> None:
    if _CONTROL_CHAR_RE.search(value):
        raise ValueError(f"{label}包含非法控制字符")


def clean_required_text(value: object, label: str, max_length: int) -> str:
    """Validate and strip a mandatory non-empty text field."""
    if value is None:
        raise ValueError(f"{label}不能为空")
    if not isinstance(value, str):
        raise TypeError(f"{label}格式无效")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label}不能为空")
    _ensure_no_control_chars(cleaned, label)
    if len(cleaned) > max_length:
        raise ValueError(f"{label}长度不能超过 {max_length} 个字符")
    return cleaned


def clean_optional_text(value: object, label: str, max_length: int) -> str:
    """Validate and strip an optional text field, returning empty string when absent."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str):
        raise TypeError(f"{label}格式无效")
    cleaned = value.strip()
    _ensure_no_control_chars(cleaned, label)
    if len(cleaned) > max_length:
        raise ValueError(f"{label}长度不能超过 {max_length} 个字符")
    return cleaned


def validate_iso_date(value: object, label: str) -> str:
    """Validate a strict YYYY-MM-DD calendar date within an accepted year range."""
    cleaned = clean_required_text(value, label, max_length=10)
    if len(cleaned) != 10 or cleaned[4] != "-" or cleaned[7] != "-":
        raise ValueError(f"{label}格式无效，应为 YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(f"{label}不是有效日期，应为 YYYY-MM-DD") from exc
    if not (_MIN_YEAR <= parsed.year <= _MAX_YEAR):
        raise ValueError(f"{label}年份超出合理范围（{_MIN_YEAR}—{_MAX_YEAR}）")
    return parsed.isoformat()


def validate_http_url(value: object, label: str, max_length: int = 2000) -> str:
    """Validate an optional http/https URL without embedded credentials."""
    cleaned = clean_optional_text(value, label, max_length=max_length)
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError(f"{label}必须是完整的 http:// 或 https:// 地址")
    if parsed.username or parsed.password:
        raise ValueError(f"{label}不能包含账号或口令凭据")
    return cleaned


def reject_unknown_fields(
    form: dict[str, Any], allowed: frozenset[str], kind_label: str
) -> None:
    """Reject unexpected keys to enforce strict input schema boundaries."""
    unknown = sorted(set(form) - allowed)
    if unknown:
        raise ValueError(f"{kind_label}包含未定义字段：{'、'.join(unknown)}")


def validate_form_dict(
    form: object,
    allowed_fields: frozenset[str],
    expected_version: int,
    form_label: str,
) -> dict[str, Any]:
    """Validate that a submitted form is a dict with allowed keys and version."""
    if not isinstance(form, dict):
        raise TypeError(f"{form_label}格式无效")
    reject_unknown_fields(form, allowed_fields, form_label)
    meta_ver = form.get("metadata_version")
    if meta_ver not in (None, expected_version, str(expected_version)):
        raise ValueError(f"{form_label}版本无效")
    return form


def compute_canonical_digest(payload: dict[str, Any]) -> str:
    """Compute a deterministic 64-char SHA-256 hex digest for canonical payloads."""
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def find_missing_text_fields(
    form: dict[str, Any], keys: tuple[str, ...] | list[str]
) -> list[str]:
    """Return field names whose string values are absent or blank."""
    return [
        key
        for key in keys
        if not isinstance(form.get(key), str) or not str(form[key]).strip()
    ]
