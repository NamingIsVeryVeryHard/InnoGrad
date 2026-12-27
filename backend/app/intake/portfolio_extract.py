"""Classify one parsed original and extract only values printed in its body.

File names are never evidence. Uncertain kinds, conflicting values and unreadable
rows stay in the result with a problem, so a teacher or agent can correct them.
"""

import html
import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from ..materials.parsing import AttachmentText
from .contracts import Material
from .paper_evidence import doi, normalized
from .portfolio_extract_labels import (
    IDENTITY,
    IGNORED,
    KIND_NAMES,
    MAX_SHORT,
    PROFILE,
    SECTIONS,
    author_list,
    clean_value,
    field_for,
    inline_labels,
    iso_date,
    label_key,
    likely_person,
)
from .portfolio_extract_table import extract_table, finish
from .portfolio_types import Citation, Document, Kind
from .storage import CSV, XLSX

MAX_CHARACTERS = 300_000
MAX_LINES = 5_000
MAX_CITATIONS = 40
MAX_QUOTE = 500
_LOW_CONFIDENCE = 0.85

_HEADINGS: tuple[tuple[Kind, str], ...] = (
    (
        "acceptance",
        (
            r"(?:录用|接收|用稿)(?:结果)?(?:通知|证明|函|通知书|证明书)|"
            r"(?:letter|notice|notification) of acceptance|acceptance (?:letter|notice|notification)"
        ),
    ),
    ("resume", r"(?:简历|履历)(?:表)?|curriculum vitae|r[eé]sum[eé]|cv"),
    (
        "proposal",
        r"开题(?:报告|申请|论证)(?:书|表)?|(?:thesis|dissertation|research) proposal(?: report)?",
    ),
    (
        "progress",
        (
            r"中期(?:考核|检查|进展|进度|答辩|总结|报告)(?:报告|总结|情况)?(?:书|表)?|"
            r"(?:研究|论文|工作)?进展(?:报告|情况表)|"
            r"(?:progress|mid-?term)(?: progress| review)? report"
        ),
    ),
    (
        "practice",
        (
            r"(?:实践|实习)(?:报告|证明|总结|鉴定|考核|登记)(?:书|表)?|"
            r"(?:internship|practice|practicum) (?:report|certificate|summary)|certificate of internship"
        ),
    ),
    (
        "award",
        r"(?:获奖|荣誉)证(?:书|明)|奖状|(?:award certificate|certificate of (?:award|merit|honou?r|achievement))",
    ),
    (
        "transcript",
        r"成绩(?:单|表|证明|总表)|(?:academic |official )*transcript(?: of (?:academic )?records)?",
    ),
    (
        "roster",
        (
            r"(?:学生|学籍)(?:基本)?(?:信息|档案|名单|登记|情况)(?:表|卡)?|学籍证明|在读证明|在学证明|"
            r"student (?:information|record|profile)|(?:certificate|proof) of enrol?lment"
        ),
    ),
)
_HEADING_PATTERNS: tuple[tuple[Kind, re.Pattern[str]], ...] = tuple(
    (
        kind,
        re.compile(
            rf"(?:^|.*[\s\u3400-\u9fff）)])(?:{pattern})[\s）)】]*(?:[（(][^（）()]{{0,20}}[)）])?",
            re.IGNORECASE,
        ),
    )
    for kind, pattern in _HEADINGS
)
_UNSUPPORTED = re.compile(
    r"(?:发明|实用新型|外观设计)?专利(?:证书|申请受理通知书)|软件著作权登记证书|"
    r"patent certificate|software copyright",
    re.IGNORECASE,
)
_REJECTED = re.compile(
    r"未(?:被|能|予|获)?录用|不予录用|不能录用|退稿|拒稿|not (?:been )?accept|\breject|\bregret\b|"
    r"unable to accept",
    re.IGNORECASE,
)
_CONDITIONAL = re.compile(
    r"拟录用|条件录用|修改后(?:再审|录用|重投)|大修|conditionally accept|"
    r"(?:minor|major) revision|subject to[^.\n]{0,40}revision",
    re.IGNORECASE,
)
_ACCEPTED = re.compile(
    r"(?:论文|稿件|文章|来稿|大作)[^。\n]{0,360}?(?:录用|接收|接受发表)|"
    r"(?:paper|manuscript|article|submission)[^.\n]{0,360}?\n?[^.\n]{0,120}?accepted",
    re.IGNORECASE,
)
_PAPER_TITLES = (
    re.compile(
        r"(?:论文|稿件|文章|来稿|大作|题为|题目为)[^《》\n]{0,30}《(?P<v>[^《》]{2,300})》"
    ),
    re.compile(
        r"(?:paper|manuscript|article|submission)[^\"“”.]{0,80}[\"“](?P<v>[^\"“”]{4,300})[\"”]",
        re.IGNORECASE,
    ),
)
_JOURNALS = (
    re.compile(
        r"(?:被|由|在|我刊|本刊|经)\s*《(?P<v>[^《》]{2,80})》[^《》。]{0,30}?(?:录用|接收|发表|刊登|刊出)"
    ),
    re.compile(r"(?:录用|接收|发表|刊登)(?:于|到|在)\s*《(?P<v>[^《》]{2,80})》"),
    re.compile(
        r"(?i:accepted (?:in|by|at)|for (?:publication|presentation) (?:in|at))\s+(?:the\s+)?"
        r"(?P<v>[A-Z][^.,;\n\"“”]{2,150})"
    ),
)
_ACCEPTED_ON = re.compile(
    r"于\s*(?P<v>\d{4}年\d{1,2}月\d{1,2}日)[^。\n]{0,40}?(?:录用|接收)|"
    r"accepted\s+on\s+(?P<e>[A-Za-z0-9, ]{8,30}?\d{4})",
    re.IGNORECASE,
)
_RANK = r"(?:特等奖|[一二三四]等奖|[金银铜]奖|[冠亚季]军|优秀奖|优胜奖|第[一二三]名|(?:first|second|third|grand) prize)"
_AWARD_RANK = re.compile(_RANK, re.IGNORECASE)
_AWARD_EVENT = re.compile(
    r"(?:在|参加|于)\s*(?P<v>[^，。；\n]{4,100}?(?:竞赛|大赛|比赛|挑战赛|锦标赛|评选|评比)[”\"」》]?)"
)
_AWARD_CONTEST = re.compile(
    r"(?i:prize|award|medal|place) (?:in|at) (?:the )?(?P<v>[A-Z][^.,;\n]{3,150})"
)
_AWARD_NAME = re.compile(
    r"(?:荣获|获得|授予|评为|获评|被评为)\s*(?P<v>[^，。；\n]{0,60}?(?:奖学金|荣誉称号|称号|优秀[^，。；\n]{0,12}|标兵|三好学生))"
)
_AWARD_PROSE = re.compile(
    rf"(?:荣获|获得|授予|awarded|won)[^。\n]{{0,80}}?(?:{_RANK}|奖学金|称号)",
    re.IGNORECASE,
)
_PERIOD = re.compile(
    r"(?P<v>\d{4}\s*[年./-]\s*\d{1,2}(?:\s*[月./-]\s*\d{1,2}日?|月)?\s*(?:至|到|~|～|—+|–|-)\s*"
    r"\d{4}\s*[年./-]\s*\d{1,2}(?:\s*[月./-]\s*\d{1,2}日?|月)?)"
)
_WORKPLACE = re.compile(
    r"在\s*(?P<v>[^，。；\s在]{2,40}?(?:公司|医院|研究院|研究所|中心|学校|集团|事务所|中学|小学|法院|银行))"
    r"[^。\n]{0,20}?(?:实习|实践)"
)
_CERTIFIED = (
    re.compile(
        r"(?:兹证明|特此证明|证明|兹有|授予)[^，。；\n]{0,24}?(?:学生|研究生)?[ \t]*(?P<v>[\u3400-\u9fff·]{2,4}?)[ \t]*(?:同学|[（(，,])"
    ),
    re.compile(
        r"^[ \t]*(?P<v>[\u3400-\u9fff·]{2,4}?)[ \t]*同学[ \t]*[:：，,]?", re.MULTILINE
    ),
    re.compile(
        r"certify\s+that\s+(?:(?:Mr|Ms|Mrs|Miss|Mx)\.?\s+)?(?P<v>[A-Z][\w'’-]*(?:[ \t]+[A-Z][\w'’-]*){1,3})"
    ),
)
_DOI = re.compile(
    r"(?:\bdoi\s*[:：]?\s*(?:https?://(?:dx\.)?doi\.org/)?|https?://(?:dx\.)?doi\.org/)"
    r"(?P<v>10\.\d{4,9}/[^\s，。；,;<>]+)",
    re.IGNORECASE,
)
_ABSTRACT = re.compile(r"^(?:\[|【)?(?:摘\s*要|abstract)\b", re.IGNORECASE)
_KEYWORDS = re.compile(
    r"^(?:\[|【)?(?:关\s*键\s*词|key\s?words|index terms)", re.IGNORECASE
)
_RUNNING_HEAD = re.compile(
    r"学报|期刊|杂志|\bjournal\b|\bproceedings\b|\bvol\b|\bissn\b|第\s*\d+\s*[卷期]|https?:|"
    r"\bdoi\b|^\W*\d+\W*$|research article|original article|arxiv",
    re.IGNORECASE,
)
_AFFILIATION = re.compile(
    r"universit|institut|department|college|laborator|school|academy|@|大学|学院|研究院|研究所",
    re.IGNORECASE,
)
_TERMINATOR = re.compile(
    r"(?:(?:指导)?(?:教师|导师|老师|学院|专家|考核|评审|单位)[^，。]{0,8}(?:意见|评语|签名|签字|盖章)|"
    r"本人签名|签名|签字|参考文献|致谢|自我评价|联系方式|获奖情况|荣誉奖项|兴趣爱好|基本信息|个人信息|"
    r"研究背景|研究意义|选题依据|选题背景|国内外研究现状|文献综述|创新点|预期成果|进度安排|研究计划|"
    r"references|bibliography|acknowledg\w*|awards?|honou?rs|contact|background|literature review|"
    r"schedule|timeline|expected outcomes?|self[- ]evaluation|interests)",
    re.IGNORECASE,
)
_REFERENCES = re.compile(
    r"^[ \t]*(?:#+[ \t]*)?(?:\d+\.?[ \t]*)?(?:references\b|bibliography\b|参考文献)",
    re.IGNORECASE | re.MULTILINE,
)
_ORDINAL = re.compile(
    r"^(?:#{1,6}\s*)?(?:(?:第?[一二三四五六七八九十]{1,3}[、.．部章]|[（(][一二三四五六七八九十\d]{1,3}[)）]|"
    r"\d{1,2}(?:\.\d{1,2})*[、.．)）]?(?=\s*[^\d\s.:：年月/-]))\s*)?"
)
_CHINESE_HEADING = re.compile(r"^(?:#{1,6}\s*)?[一二三四五六七八九十]{1,3}、.{1,30}$")
_NUMBERED_AUTHOR = re.compile(r"\d{1,3}[.、．)]\s*\S.*")
_CELL = re.compile(r"<t[dh]\b[^>]{0,200}>(.*?)</t[dh]>", re.IGNORECASE)
_TAG = re.compile(r"<[^<>]{1,200}>")
_GRADE = re.compile(
    r"(?:100|\d{1,2})(?:\.\d{1,2})?|[A-F][+-]?|优秀|优|良好|良|中等|中|及格|不及格|合格|不合格|通过|未通过|免修|pass|fail",
    re.IGNORECASE,
)
_TERM = re.compile(
    r"(?:19|20)\d\d.*|第?[一二三四五六七八1-8]\s*学期|[春夏秋冬]季?(?:学期)?|(?:spring|summer|fall|autumn|winter)\b.*",
    re.IGNORECASE,
)
_TABLE_FOOTER = re.compile(
    r"合计|总学分|总计|平均|绩点|gpa|打印|日期|盖章|教务|注[:：]|说明|[:：]|第\s*\d+\s*页|^\W*\d+\W*$|page",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class _Line:
    text: str
    quote: str
    block: AttachmentText


@dataclass
class _Found:
    values: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    evidence: list[Citation] = field(default_factory=list[Citation])
    problems: list[str] = field(default_factory=list[str])

    def cite(self, name: str, quote: str, block: AttachmentText) -> None:
        if sum(item.field == name for item in self.evidence) < MAX_CITATIONS:
            self.evidence.append(_citation(name, quote, block))

    def add(self, name: str, raw: str, quote: str, block: AttachmentText) -> bool:
        value, problem = clean_value(name, raw, strict=False)
        if problem:
            self.problems.append(problem)
        if value is None and not problem:
            return False
        self.cite(name, quote, block)
        if value is not None:
            seen = self.values.setdefault(name, [])
            if name in SECTIONS or normalized(value) not in map(normalized, seen):
                seen.append(value)
        return value is not None

    def fields(self) -> dict[str, str]:
        result: dict[str, str] = {}
        for name, values in self.values.items():
            if name in SECTIONS:
                text = "\n".join(values)
                if len(text) > 8000:
                    self.problems.append(f"{name} 栏目过长，请核对原件")
                else:
                    result[name] = text
            elif name in ("student_number", "name"):
                parts = [part for value in values for part in value.split("、")]
                result[name] = "、".join(dict.fromkeys(parts))
            elif len(values) == 1:
                result[name] = values[0]
            else:
                shown = " / ".join(value[:80] for value in values[:3])
                self.problems.append(f"{name} 有多个不同值，请核对：{shown}")
        return result


def _citation(name: str, quote: str, block: AttachmentText) -> Citation:
    return Citation(
        field=name,
        quote=quote.strip()[:MAX_QUOTE],
        page_number=block.page_number,
        paragraph_id=block.paragraph_id,
    )


def _lines(blocks: list[AttachmentText]) -> Iterator[_Line]:
    for block in blocks:
        for raw in block.text.splitlines():
            stripped = raw.strip()
            parts = [stripped]
            if "<td" in stripped or "<th" in stripped:
                parts = _CELL.findall(stripped)
            elif stripped.count("|") >= 3 and stripped.startswith("|"):
                parts = [
                    part
                    for part in stripped.split("|")
                    if not re.fullmatch(r"[\s:-]*", part)
                ]
            for part in parts:
                quote = part.strip()
                text = html.unescape(_TAG.sub("", quote)) if "<" in quote else quote
                text = text.strip().strip("*").strip()
                if text:
                    yield _Line(text, quote, block)


def _plain_heading(text: str) -> str:
    if len(text) > 200:
        return text
    value = _ORDINAL.sub("", text, count=1).strip(" \t　:：【】[]*#")
    if re.search(r"[\u3400-\u9fff]", value):
        value = re.sub(r"[\s/|]+[A-Za-z][A-Za-z &/]*$", "", value)
    return value


def _sole_label(kind: Kind, text: str) -> str | None:
    value = _plain_heading(text)
    return field_for(kind, value) if len(value) <= 40 else None


def _heading_kinds(lines: list[_Line]) -> list[Kind]:
    kinds: list[Kind] = []
    for line in lines[:10]:
        text = _plain_heading(line.text)
        if len(text) > 60 or re.search(r"[:：，。；《》\"“”]", text):
            continue
        compact = (
            re.sub(r"[ \t　]+", "", text)
            if re.search(r"[\u3400-\u9fff]", text)
            else text
        )
        for kind, pattern in _HEADING_PATTERNS:
            if pattern.fullmatch(compact) and kind not in kinds:
                kinds.append(kind)
    return kinds


def _structure_kinds(lines: list[_Line], front: list[_Line]) -> set[Kind]:
    text = "\n".join(line.text for line in lines)
    head = "\n".join(line.text for line in front)
    kinds: set[Kind] = set()

    def sections(kind: Kind) -> set[str]:
        found: set[str] = set()
        for line in lines:
            name = _sole_label(kind, line.text)
            if name is None:
                match = inline_labels(kind).match(_ORDINAL.sub("", line.text, count=1))
                name = field_for(kind, match["label"]) if match else None
            if name:
                found.add(name)
        return found

    if len(sections("resume") & SECTIONS) >= 2:
        kinds.add("resume")
    if {"content", "methods"} <= sections("proposal"):
        kinds.add("proposal")
    if len(sections("progress") & {"progress", "problems", "plan"}) >= 2:
        kinds.add("progress")
    if {"organization", "period"} <= sections("practice"):
        kinds.add("practice")
    if {"course", "grade"} <= sections("transcript") or _grid_start(
        lines, "transcript"
    ):
        kinds.add("transcript")
    if len(lines) <= 40 and (
        _AWARD_PROSE.search(text) or {"title", "issuer"} <= sections("award")
    ):
        kinds.add("award")
    if len(lines) <= 60 and _ACCEPTED.search(text):
        kinds.add("acceptance")
    elif (
        _DOI.search(head)
        or {"title", "authors"} <= sections("paper")
        or {"title", "journal"} <= sections("paper")
        or (
            any(_ABSTRACT.match(line.text) for line in front)
            and any(_KEYWORDS.match(line.text) for line in front)
        )
    ):
        kinds.add("paper")
    if "resume" in kinds:
        kinds -= {"paper", "award"}
    if not kinds:
        labels = sections("roster")
        if {"student_number", "name"} <= labels and labels & PROFILE:
            kinds.add("roster")
    return kinds


def _classify(lines: list[_Line], front: list[_Line]) -> tuple[Kind, str | None]:
    head = "\n".join(line.text for line in lines[:60])
    if any(
        len(line.text) <= 60 and _UNSUPPORTED.search(line.text) for line in lines[:5]
    ):
        return "unknown", "暂不支持此材料类型，请核对"
    headings = _heading_kinds(lines)
    if len(headings) > 1 and headings[0] != "resume":
        return "unknown", "正文包含多个材料类型标题，请拆分或确认类别"
    kinds = set(headings[:1]) or _structure_kinds(lines, front)
    if "acceptance" in kinds and _REJECTED.search(head):
        return "unknown", "正文表示稿件未被录用，请核对"
    if len(kinds) == 1:
        return next(iter(kinds)), None
    if kinds:
        names = "、".join(sorted(KIND_NAMES[kind] for kind in kinds))
        return "unknown", f"材料可能属于{names}，请确认类别"
    return "unknown", "未能根据正文确定材料类别，请核对"


def _entries(kind: Kind, text: str) -> list[tuple[str, str, int]]:
    prefix = _ORDINAL.match(text)
    offset = prefix.end() if prefix else 0
    matches = [
        match
        for match in inline_labels(kind).finditer(text, offset)
        if not re.search(
            r"(?:导师|教师|老师|指导|负责人|联系人|supervisor|advisor|teacher|school|university|file|company|contact|project)[ \t]+$",
            text[max(0, match.start() - 40) : match.start()],
            re.IGNORECASE,
        )
    ]
    if not matches or matches[0].start() != offset:
        matches = [
            match
            for match in matches
            if field_for(kind, match["label"]) in ("student_number", "name", "")
        ]
    entries: list[tuple[str, str, int]] = []
    for index, match in enumerate(matches):
        name = field_for(kind, match["label"]) or ""
        if name in SECTIONS or name == "title":
            following = [
                later
                for later in matches[index + 1 :]
                if field_for(kind, later["label"]) not in ("", *PROFILE)
                and name not in SECTIONS
            ]
            end = following[0].start() if following else len(text)
        else:
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        value = text[match.end() : end].strip(" \t　,，;；|")
        if name not in SECTIONS:
            value = value[: MAX_SHORT + 1]
        if name not in SECTIONS and name not in ("title", "authors"):
            value = re.split(r"[ \t　]+[^\s:：]{1,12}[:：]", value, maxsplit=1)[0]
            value = value.strip(" \t　,，;；|。") if name != "doi" else value
        entries.append((name, value, match.start()))
        if name in SECTIONS:
            break
    return entries


def _pairs(kind: Kind, text: str) -> list[tuple[str, str, int]]:
    tokens = text.split(maxsplit=40)
    first = field_for(kind, tokens[0]) if tokens else None
    if (
        first
        and first not in SECTIONS
        and len(tokens) > 1
        and re.fullmatch(r"[\u3400-\u9fff]{4,}", tokens[0])
        and all(field_for(kind, token) is None for token in tokens[1:])
    ):
        return [(first, text[len(tokens[0]) :].strip(), 0)]
    if len(tokens) < 2 or len(tokens) % 2 or len(tokens) > 12:
        return []
    labels = [field_for(kind, token) for token in tokens[::2]]
    values = tokens[1::2]
    if any(label is None for label in labels) or any(
        field_for(kind, value) is not None for value in values
    ):
        return []
    if len(labels) == 1 and (
        labels[0] not in ("student_number", "name")
        or clean_value(labels[0], values[0])[0] is None
        or (labels[0] == "name" and not likely_person(values[0]))
    ):
        return []
    return [
        (label or "", value, 0) for label, value in zip(labels, values, strict=True)
    ]


def _header_run(kind: Kind, lines: list[_Line], start: int) -> list[str]:
    run: list[str] = []
    for line in lines[start : start + 20]:
        name = field_for(kind, line.text) if len(line.text) <= 30 else None
        if name is None or name in SECTIONS:
            break
        run.append(name)
    return run


def _read(kind: Kind, lines: list[_Line], found: _Found) -> None:
    current: str = ""
    pending: str = ""
    index = 0
    while index < len(lines):
        line = lines[index]
        index += 1
        run = _header_run(kind, lines, index - 1)
        if len(run) >= 2 and not current:
            # DOCX omits empty cells. Accept a horizontal row only at an exact boundary.
            start = index - 1 + len(run)
            values = lines[start : start + len(run)]
            after = lines[start + len(run) : start + len(run) + 1]
            exact = len(values) == len(run) and (
                not after
                or _sole_label(kind, after[0].text) is not None
                or bool(_entries(kind, after[0].text))
            )
            checked = [name for name in run if name in ("student_number", "name")]
            valid = all(
                clean_value(name, value.text)[0]
                for name, value in zip(run, values, strict=False)
                if name in checked
            )
            clear = not any(
                _sole_label(kind, value.text) is not None for value in values
            )
            if exact and checked and valid and clear:
                for name, value in zip(run, values, strict=True):
                    if name:
                        found.add(name, value.text, value.quote, value.block)
                index = start + len(run)
            else:
                alone = len(values) < 2 or bool(
                    _sole_label(kind, values[1].text) is not None
                    or _entries(kind, values[1].text)
                )
                pending = run[-1] if alone else ""
                index = start
            continue
        entries = _entries(kind, line.text) or (
            [] if current or pending else _pairs(kind, line.text)
        )
        if current in ("education", "research", "internships"):
            entries = [entry for entry in entries if entry[0] not in (*PROFILE, "")]
        if entries and (
            current
            and entries[0][2] > 0
            and entries[0][0] in ("student_number", "name")
        ):
            entries = []
        if entries:
            pending = current = ""
            for name, value, _ in entries:
                if not name:
                    continue
                if name == "authors":
                    following = [value] if value else []
                    quotes = [line]
                    while index < len(lines) and (
                        _NUMBERED_AUTHOR.fullmatch(lines[index].text)
                        and (not following or _NUMBERED_AUTHOR.fullmatch(following[0]))
                    ):
                        following.append(lines[index].text)
                        quotes.append(lines[index])
                        index += 1
                    value = "\n".join(following)
                    if value:
                        found.add(name, value, line.quote, line.block)
                        for extra in quotes[1:]:
                            found.cite(name, extra.quote, extra.block)
                elif value:
                    found.add(name, value, line.quote, line.block)
                if name in SECTIONS:
                    current = name
                elif not value:
                    pending = name
            continue
        sole = _sole_label(kind, line.text)
        if sole is not None and not (current and sole in ("", *PROFILE)):
            current = sole if sole in SECTIONS else ""
            pending = "" if current else sole
            continue
        plain = _plain_heading(line.text)
        if _TERMINATOR.fullmatch(plain) or (
            current and _CHINESE_HEADING.match(line.text)
        ):
            current = pending = ""
            continue
        if pending:
            if pending in ("student_number", "name"):
                value, _ = clean_value(pending, line.text)
                if value:
                    found.add(pending, line.text, line.quote, line.block)
            else:
                found.add(pending, line.text, line.quote, line.block)
            pending = ""
        elif current:
            found.add(current, line.text, line.quote, line.block)


def _search(
    found: _Found,
    name: str,
    patterns: tuple[re.Pattern[str], ...],
    blocks: list[AttachmentText],
) -> None:
    if name in found.values:
        return
    for block in blocks:
        for pattern in patterns:
            for match in pattern.finditer(block.text[:20_000]):
                raw = next(value for value in match.groupdict().values() if value)
                joiner = "" if re.search(r"[\u3400-\u9fff]\s*\n", raw) else " "
                value = joiner.join(part.strip() for part in raw.splitlines())
                value = value.strip(' \t“”"「」《》')
                found.add(name, value, match[0], block)


def _names_from_prose(
    found: _Found, lines: list[_Line], blocks: list[AttachmentText]
) -> bool:
    for block in blocks[:40]:
        for pattern in _CERTIFIED:
            for match in pattern.finditer(block.text[:20_000]):
                if likely_person(match["v"]):
                    found.add("name", match["v"], match[0], block)
        if "name" in found.values:
            return True
    for line in [item for item in lines[:2] if len(item.text) <= 80]:
        text = re.sub(
            r"(?:的)?(?:个人)?简历$|\s+(?:resume|cv)$",
            "",
            line.text,
            flags=re.IGNORECASE,
        )
        if (
            likely_person(text)
            and label_key(text) not in IGNORED
            and _sole_label("resume", text) is None
        ):
            found.add("name", text, line.quote, line.block)
            return True
    return False


def _byline(found: _Found, front: list[_Line]) -> None:
    if "title" in found.values or "authors" in found.values:
        return
    end = next((i for i, line in enumerate(front) if _ABSTRACT.match(line.text)), 0)
    lines = front[: min(end, 12)]
    while lines and _RUNNING_HEAD.search(lines[0].text):
        lines = lines[1:]
    for index, line in enumerate(lines[1:5], 1):
        text = re.sub(r"(?<=[^\W\d_])[\d*†‡]+(?:[,，][\d*†‡]+)*", "", line.text)
        authors, problem = author_list(text)
        if (
            problem
            or not authors
            or not all(likely_person(author) for author in authors)
        ):
            continue
        rest = lines[index + 1 :]
        if not rest or not _AFFILIATION.search(rest[0].text):
            continue
        titles = lines[:index]
        chinese = re.search(r"[\u3400-\u9fff]", titles[0].text)
        title = ("" if chinese else " ").join(item.text for item in titles)
        if not 4 <= len(title) <= 500:
            return
        found.values["title"] = [title]
        for item in titles:
            found.cite("title", item.quote, item.block)
        if len(titles) > 1:
            found.problems.append("题目由多行版面文字组成，请核对")
        found.values["authors"] = ["、".join(authors)]
        found.cite("authors", line.quote, line.block)
        return


def _valid_cell(name: str, value: str) -> bool:
    if name == "grade":
        return _GRADE.fullmatch(value) is not None
    if name == "credits":
        return (
            re.fullmatch(r"\d{1,2}(?:\.\d{1,2})?", value) is not None
            and float(value) <= 30
        )
    if name == "term":
        return _TERM.fullmatch(value) is not None
    if name == "course":
        return (
            re.search(r"[^\W\d_]", value) is not None
            and _GRADE.fullmatch(value) is None
            and _TERM.fullmatch(value) is None
            and _TABLE_FOOTER.search(value) is None
        )
    if name in ("student_number", "name"):
        cleaned, _ = clean_value(name, value)
        return cleaned is not None and "、" not in cleaned
    return bool(value)


def _period(columns: list[str]) -> list[str]:
    for size in range(2, len(columns) // 2 + 1):
        if len(columns) % size == 0 and columns == columns[:size] * (
            len(columns) // size
        ):
            return columns[:size]
    return columns


def _grid_start(lines: list[_Line], kind: Kind) -> tuple[list[str], int, bool] | None:
    required = (
        {"course", "grade"} if kind == "transcript" else {"student_number", "name"}
    )
    for index, line in enumerate(lines):
        tokens = [field_for(kind, token) for token in line.text.split()]
        columns = [token for token in tokens if token is not None]
        if len(columns) == len(tokens) >= 2 and required <= set(columns):
            return columns, index + 1, True
        run = _header_run(kind, lines, index)
        if len(run) >= 2 and required <= set(run):
            return run, index + len(run), False
    return None


def _split_row(columns: list[str], tokens: list[str]) -> list[str] | None:
    extra = len(tokens) - len(columns)
    if extra < 0 or extra > 15:
        return None
    options: list[list[str]] = []

    def split(column: int, position: int, spare: int, cells: list[str]) -> None:
        if column == len(columns):
            if not spare:
                options.append(cells)
            return
        name = columns[column]
        flexible = name in ("course", "term", "name", "major", "direction")
        for width in range(1, (spare if flexible else 0) + 2):
            cell = " ".join(tokens[position : position + width])
            if len(options) < 2 and _valid_cell(name, cell):
                split(column + 1, position + width, spare - width + 1, [*cells, cell])

    split(0, 0, extra, [])
    return options[0] if len(options) == 1 else None


def _grid(
    kind: Kind, lines: list[_Line], columns: list[str], start: int, in_line: bool
) -> tuple[list[list[tuple[str, str, _Line]]], list[_Line]]:
    rows: list[list[tuple[str, str, _Line]]] = []
    unread: list[_Line] = []
    if in_line:
        width = _period(columns)
        for line in lines[start:]:
            tokens = line.text.split()
            if [field_for(kind, token) for token in tokens] == columns:
                continue
            cells = _split_row(columns, tokens)
            names = columns
            if cells is None and width != columns:
                cells, names = _split_row(width, tokens), width
            if cells is not None:
                size = len(width)
                for offset in range(0, len(cells), size):
                    rows.append(
                        [
                            (name, cell, line)
                            for name, cell in zip(
                                names[offset : offset + size],
                                cells[offset : offset + size],
                                strict=True,
                            )
                        ]
                    )
            elif len(tokens) > 1 and not _TABLE_FOOTER.search(line.text):
                unread.append(line)
        return rows, unread
    columns = _period(columns)
    size = len(columns)
    index = start
    while index < len(lines):
        if _header_run(kind, lines, index)[:size] == columns:
            index += size
            continue
        chunk = lines[index : index + size]
        if len(chunk) == size and all(
            _valid_cell(name, cell.text)
            for name, cell in zip(columns, chunk, strict=True)
        ):
            rows.append(
                [
                    (name, cell.text, cell)
                    for name, cell in zip(columns, chunk, strict=True)
                ]
            )
            index += size
            continue
        if not _TABLE_FOOTER.search(chunk[0].text):
            unread.extend(lines[index:])
        break
    return rows, unread


def _grid_documents(
    kind: Kind, lines: list[_Line], weak: bool, problems: list[str]
) -> list[Document]:
    table = _grid_start(lines, kind)
    if table is None:
        return []
    columns, start, in_line = table
    rows, unread = _grid(kind, lines, columns, start, in_line)
    if kind == "roster" and len(rows) < 2:
        return []
    header = _Found()
    width = 1 if in_line else len(columns)
    _read(kind, lines[: start - width], header)
    if kind == "transcript" and not in_line and rows:
        last = rows[-1][-1][2]
        _read(kind, lines[lines.index(last) + 1 :], header)
    elif kind == "transcript" and in_line:
        used = {id(cell[2]) for row in rows for cell in row}
        _read(kind, [line for line in lines[start:] if id(line) not in used], header)
    if kind == "transcript" and "name" not in header.values:
        weak = (
            _names_from_prose(header, [], [line.block for line in lines[:start]])
            or weak
        )
    result: list[Document] = []
    for row in rows:
        found = _Found(
            {name: list(values) for name, values in header.values.items()},
            list(header.evidence),
            [*problems, *header.problems],
        )
        for name in {item[0] for item in row if item[0]}:
            found.values.pop(name, None)
            found.evidence = [item for item in found.evidence if item.field != name]
        for name, value, line in row:
            if name:
                found.add(name, value, line.quote, line.block)
        result.append(
            finish(kind, found.fields(), found.evidence, found.problems, weak)
        )
    if unread:
        result.append(
            Document(
                kind="unknown",
                title=f"未识别的{KIND_NAMES[kind]}行",
                fields={
                    name: value
                    for name, value in header.fields().items()
                    if name in ("student_number", "name")
                },
                evidence=[
                    *(
                        item
                        for item in header.evidence
                        if item.field in ("student_number", "name")
                    ),
                    *(
                        _citation("document", line.quote, line.block)
                        for line in unread[:MAX_CITATIONS]
                    ),
                ],
                weak_identity=weak,
                problem="部分表格行无法按列对应，请核对原件",
            )
        )
    return result


def _papers(
    kind: Kind, found: _Found, front: list[_Line], blocks: list[AttachmentText]
) -> None:
    if kind == "acceptance":
        _search(found, "title", _PAPER_TITLES, blocks)
        _search(found, "journal", _JOURNALS, blocks)
        _search(found, "acceptance_date", (_ACCEPTED_ON,), blocks)
    else:
        _byline(found, front)
    for block in blocks:
        for match in _DOI.finditer(block.text[:20_000]):
            value = doi(match["v"])
            if value and value not in found.values.get("doi", []):
                found.add("doi", value, match[0], block)
    text = "\n".join(block.text for block in blocks)
    if _CONDITIONAL.search(text) and kind == "acceptance":
        found.problems.append("录用附有条件，请核对状态")
    elif kind == "acceptance" and "publication_status" not in found.values:
        for block in blocks:
            match = _ACCEPTED.search(block.text[:20_000])
            if match:
                found.values["publication_status"] = ["accepted"]
                found.cite("publication_status", match[0], block)
                return
        heading = next(
            (line for line in front[:10] if _heading_kinds([line]) == ["acceptance"]),
            None,
        )
        if heading and "结果" not in heading.text:
            found.values["publication_status"] = ["accepted"]
            found.cite("publication_status", heading.quote, heading.block)


def _awards(found: _Found, lines: list[_Line], blocks: list[AttachmentText]) -> None:
    _search(found, "title", (_AWARD_EVENT, _AWARD_CONTEST), blocks)
    _search(found, "title", (_AWARD_NAME,), blocks)
    if "level" not in found.values:
        for block in blocks:
            for match in _AWARD_RANK.finditer(block.text[:20_000]):
                found.add("level", match[0], match[0], block)
    if "date" not in found.values:
        dates = [
            line
            for line in lines
            if len(line.text) <= 30
            and iso_date(line.text)
            and line.text[-1:] in "日0123456789"
        ]
        if len(dates) == 1:
            found.add("date", dates[0].text, dates[0].quote, dates[0].block)


def _limited(blocks: list[AttachmentText]) -> tuple[list[_Line], bool]:
    lines: list[_Line] = []
    size = 0
    for line in _lines(blocks):
        size += len(line.text)
        if size > MAX_CHARACTERS or len(lines) >= MAX_LINES:
            return lines, True
        lines.append(line)
    return lines, False


def _front_matter(blocks: list[AttachmentText]) -> list[AttachmentText]:
    matter: list[AttachmentText] = []
    for block in [item for item in blocks if item.page_number in (None, 1)][:40]:
        reference = _REFERENCES.search(block.text)
        text = block.text[: reference.start()] if reference else block.text
        matter.append(block.model_copy(update={"text": text[:20_000]}))
        if reference:
            break
    return matter


def _unknown(lines: list[_Line], problem: str, weak: bool) -> Document:
    found = _Found()
    _read("unknown", lines[:200], found)
    evidence = [
        *found.evidence,
        *(_citation("document", line.quote, line.block) for line in lines[:3]),
    ]
    title = lines[0].text[:120] if lines else KIND_NAMES["unknown"]
    return Document(
        kind="unknown",
        title=title,
        fields={key: value for key, value in found.fields().items() if key in IDENTITY},
        evidence=evidence,
        weak_identity=weak,
        problem=problem,
    )


def extract_documents(material: Material) -> list[Document]:
    """Return stable proposals: one per spreadsheet or transcript row, otherwise one."""
    if material.media_type in (CSV, XLSX):
        return extract_table(material)
    lines, truncated = _limited(material.blocks)
    ocr = material.media_type.startswith("image/") or any(
        block.parser not in (None, "native", "docx") or block.ocr_confidence is not None
        for block in material.blocks
    )
    problems: list[str] = []
    if truncated:
        problems.append("材料超出提取上限，仅处理了前部内容")
    if any(
        block.ocr_confidence is not None and block.ocr_confidence < _LOW_CONFIDENCE
        for block in material.blocks
    ):
        problems.append("OCR 置信度较低，请核对原件")
    if not lines:
        return [_unknown([], "未取得可用正文，请核对原件", True)]
    blocks = material.blocks
    matter = _front_matter(blocks)
    front = list(_lines(matter))
    kind, problem = _classify(lines, front)
    if problem:
        return [_unknown(lines, "；".join([problem, *problems]), ocr)]
    if kind in ("transcript", "roster"):
        documents = _grid_documents(kind, lines, ocr, problems)
        if documents:
            return documents
    found = _Found(problems=problems)
    if kind in ("paper", "acceptance"):
        lines, blocks = front, matter
    _read(kind, lines, found)
    if kind in ("paper", "acceptance"):
        _papers(kind, found, lines, blocks)
    elif kind == "award":
        _awards(found, lines, blocks)
    elif kind == "practice":
        _search(found, "period", (_PERIOD,), blocks)
        _search(found, "organization", (_WORKPLACE,), blocks)
    weak = ocr
    if "name" not in found.values and kind not in ("paper", "acceptance"):
        weak = (
            _names_from_prose(found, lines if kind == "resume" else [], blocks) or weak
        )
    fields = found.fields()
    if kind == "resume" and not SECTIONS & fields.keys():
        found.problems.append("未识别出简历栏目，请核对原件")
    if kind == "progress" and not SECTIONS & fields.keys():
        found.problems.append("未识别出中期进展内容，请核对原件")
    return [finish(kind, fields, found.evidence, found.problems, weak)]
