import re
import unicodedata
from datetime import date
from functools import lru_cache

from .paper_evidence import doi, names
from .portfolio_types import Kind

IDENTITY = {
    "student_number": "学号|学籍号|学生学号|学生编号|学生号|学籍编号|student number|student no|student id|matriculation number",
    "name": "姓名|学生姓名|研究生姓名|学生|姓名（中文）|name|student name|full name",
    "degree": "学位|学位层次|学历层次|培养层次|研究生类型|攻读学位|degree",
    "year": "年级|入学年份|入学年级|入学年度|year|grade|enrollment year",
    "major": "专业|专业名称|所学专业|学科专业|就读专业|major",
    "direction": "研究方向|专业方向|方向|研究领域|direction|research direction|research area",
    "stage": "培养阶段|当前阶段|阶段|stage",
}
_PAPER = {
    "title": "论文题名|论文题目|论文标题|论文名称|文章题名|文章题目|文章标题|稿件题目|稿件标题|题名|题目|标题|名称|成果名称|title|article title|paper title|manuscript title",
    "authors": "作者顺序|作者列表|论文作者|全部作者|作者|作者（按署名顺序）|author|authors|author list|byline",
    "doi": "doi|doi号|digital object identifier",
    "journal": "期刊名称|期刊|刊物名称|刊名|发表期刊|录用期刊|发表刊物|会议名称|期刊/会议|journal|journal name|venue|conference",
    "publication_status": "发表状态|论文状态|录用状态|状态|publication status|status",
    "publication_date": "发表日期|发表时间|正式发表日期|出版日期|出版时间|刊发日期|刊发时间|published|published on|published online|publication date|date published",
    "acceptance_date": "录用日期|录用时间|接受日期|接收日期|accepted|accepted on|acceptance date|date accepted",
}
LABELS: dict[Kind, dict[str, str]] = {
    "paper": _PAPER,
    "acceptance": _PAPER,
    "resume": {
        "education": "教育背景|教育经历|学习经历|education|educational background|education background",
        "research": "科研经历|研究经历|项目经历|科研项目|科研成果|research|research experience|projects|publications",
        "internships": "实习经历|工作经历|实践经历|实习与实践|实习实践|internship|internships|internship experience|work experience|experience",
        "skills": "专业技能|技能|技能特长|个人技能|技能证书|skills|technical skills",
    },
    "proposal": {
        "title": "论文题目|论文标题|开题题目|课题名称|课题题目|研究题目|选题名称|选题|题目|标题|名称|title|topic|thesis title|proposal title|research title",
        "content": "研究内容|主要研究内容|课题研究内容|内容|research content|research contents|content",
        "methods": "研究方法|技术路线|研究方法与技术路线|研究方法和技术路线|研究方案|methods|methodology|research methods|method",
        "name": "申请人|报告人|研究生",
    },
    "progress": {
        "title": "论文题目|课题名称|课题题目|研究题目|题目|标题|名称|title|topic|thesis title",
        "progress": "研究进展|工作进展|进展情况|目前进展|当前进展|论文进展|已完成工作|已完成的工作|已完成内容|progress|current progress|work completed|completed work",
        "results": "阶段性成果|阶段成果|已取得成果|取得的成果|研究成果|成果|results|achievements|interim results",
        "problems": "存在问题|存在的问题|主要问题|问题与困难|存在的问题与困难|problems|issues|challenges",
        "plan": "下一步计划|下一阶段计划|后续计划|下一步工作计划|后续工作计划|工作计划|plan|next steps|future plan|future work",
        "name": "申请人|报告人|研究生",
    },
    "practice": {
        "title": "实践名称|实践项目|实践主题|实习项目|题目|标题|名称|title|practice title",
        "organization": "实习单位|实践单位|实习单位名称|实践单位名称|单位名称|实践地点|organization|organisation|company|host organization",
        "period": "实习时间|实践时间|实习期间|实践期间|实习起止时间|实践起止时间|起止时间|起止日期|period|duration|internship period",
        "content": "实践内容|实习内容|主要工作|工作内容|内容|content|responsibilities|duties",
        "results": "实践成果|实习成果|实践收获|实习收获|实践总结|实习总结|成果|results|outcomes",
        "name": "实习生|实践人|intern",
    },
    "award": {
        "title": "奖项名称|获奖名称|奖励名称|荣誉名称|竞赛名称|比赛名称|获奖项目|奖项|题目|标题|名称|award|award name|award title|competition|title",
        "level": "获奖等级|获奖级别|奖项等级|奖项级别|奖励等级|奖励级别|奖次|等级|级别|award level|level|prize",
        "date": "获奖日期|获奖时间|颁奖日期|颁奖时间|颁发日期|颁发时间|发证日期|日期|时间|award date|date|date of award",
        "issuer": "颁发单位|颁奖单位|授奖单位|颁发机构|颁奖机构|发证机构|发证单位|授予单位|主办单位|issuer|issued by|awarded by|organizer",
        "certificate_number": "证书编号|证书号|获奖证书编号|编号|certificate number|certificate no|certificate id|number",
        "name": "获奖人|获奖者|获奖学生|获奖人员|团队成员|参赛队员|winner|recipient|awardee",
    },
    "transcript": {
        "course": "课程名称|课程|课程名|科目|course|course name|course title|subject",
        "grade": "成绩|课程成绩|总评成绩|最终成绩|总成绩|分数|得分|grade|score|mark|final grade",
        "credits": "学分|课程学分|credit|credits|credit hours",
        "term": "学期|开课学期|修读学期|学年学期|考试学期|term|semester",
    },
    "roster": {},
    "unknown": {},
}
SECTIONS = frozenset(
    [
        "education",
        "research",
        "internships",
        "skills",
        "content",
        "methods",
        "progress",
        "results",
        "problems",
        "plan",
    ]
)
PROFILE = frozenset({"degree", "year", "major", "direction", "stage"})
_IGNORED = (
    "导师|导师姓名|指导教师|指导教师姓名|指导老师|校外导师|性别|学院|院系|所在学院|培养单位|"
    "电话|联系电话|手机|邮箱|电子邮箱|民族|籍贯|政治面貌|出生日期|出生年月|身份证号|联系方式|地址|"
    "备注|日期|签名|签字|序号|课程性质|课程类别|课程类型|课程代码|课程编号|课程号|学时|绩点|考试性质|"
    "学校|班级|学制|通讯作者|第一作者|关键词|摘要|投稿日期|稿件编号|卷期|页码|"
    "teacher|supervisor|supervisor name|advisor|advisor name|gender|department|college|school|school name|"
    "phone|email|e-mail|address|date|signature|no|course code|course type|hours|gpa|remarks|"
    "abstract|keywords|corresponding author|received|manuscript id|volume|issue|pages"
)
_GENERIC = frozenset(
    [
        "题目",
        "标题",
        "题名",
        "名称",
        "成果名称",
        "title",
        "topic",
        "论文题目",
        "论文标题",
        "内容",
        "content",
        "成果",
        "results",
        "状态",
        "status",
        "日期",
        "时间",
        "date",
        "等级",
        "级别",
        "level",
        "编号",
        "number",
        "单位名称",
        "起止时间",
        "起止日期",
        "选题",
        "period",
        "duration",
        "research",
        "experience",
        "publications",
        "projects",
        "progress",
        "plan",
        "issues",
        "problems",
        "method",
        "methods",
        "award",
        "奖项",
    ]
)
KIND_NAMES: dict[Kind, str] = {
    "paper": "论文",
    "acceptance": "录用证明",
    "resume": "个人简历",
    "proposal": "开题报告",
    "progress": "中期进展",
    "practice": "实践材料",
    "award": "获奖材料",
    "transcript": "课程成绩",
    "roster": "学生学籍",
    "unknown": "未识别材料",
}
_KIND_VALUES: tuple[tuple[Kind, str], ...] = (
    ("acceptance", r"(?:论文)?录用(?:证明|通知|通知书|函)?|acceptance(?: letter)?"),
    (
        "paper",
        r"(?:学术|期刊|会议|发表)?论文|(?:journal |conference )?(?:paper|article)",
    ),
    ("resume", r"(?:个人)?简历|resume|cv"),
    ("proposal", r"(?:论文)?开题(?:报告)?|(?:thesis )?proposal"),
    ("progress", r"中期(?:报告|考核|检查|进展)?|进展(?:报告)?|progress(?: report)?"),
    ("practice", r"(?:社会|专业)?(?:实践|实习)(?:报告|证明)?|practice|internship"),
    ("award", r"获奖|奖项|奖励|荣誉|竞赛(?:获奖)?|awards?|competition"),
    ("transcript", r"(?:课程)?成绩(?:单)?|transcript"),
    ("roster", r"学籍|(?:学生)?名单|学生(?:信息|档案)|roster"),
)
KIND_HEADERS = frozenset(
    [
        "类型",
        "材料类型",
        "成果类型",
        "类别",
        "成果类别",
        "材料类别",
        "type",
        "kind",
        "category",
        "materialtype",
    ]
)
_UNSUPPORTED = re.compile(
    r"专利|软著|软件著作权|著作权|patent|software copyright", re.IGNORECASE
)
MISSING = re.compile(
    r"(?:无|未知|待补|暂无|待定|未定|none|null|tbd|n/a|[-—/]+)", re.IGNORECASE
)
MAX_SHORT = 4_000
_NUMBER_LIST = re.compile(
    r"[A-Za-z0-9_-]+(?:\s*[、,;/]\s*(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]+)*(?![A-Za-z0-9_-])"
)
_NUMBER = re.compile(r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9][A-Za-z0-9_-]{2,31}")
SURNAMES = frozenset(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于傅皮卞齐康伍余元卜顾孟平黄和穆萧尹姚邵湛汪祁毛狄米贝明臧计成戴宋庞熊纪舒屈项祝董梁杜阮蓝闵席季贾路娄江童颜郭梅盛林钟徐邱骆高夏蔡田樊胡凌霍虞万柯管卢莫房丁邓洪包左石崔吉龚程邢裴陆荣翁甄曲封储靳段焦谷车侯全班秋仲宫宁仇甘厉武符刘景詹龙叶黎白蒲赖卓乔温庄晏柴瞿阎连习向古易廖耿匡文关欧沙游司上诸东尉公肖闫覃涂"
)
_LATIN_NAME = re.compile(
    r"[A-Z][A-Za-z'’.-]*(?:[ \t]+(?:(?:van|von|de|der|den|la|bin|al)[ \t]+)*[A-Z][A-Za-z'’.-]*){1,4}"
)
_MONTHS = {
    name: number
    for number, name in enumerate(
        [
            "jan",
            "feb",
            "mar",
            "apr",
            "may",
            "jun",
            "jul",
            "aug",
            "sep",
            "oct",
            "nov",
            "dec",
        ],
        1,
    )
}
_DATES = (
    re.compile(
        r"(?P<y>\d{4})\s*[-/.年]\s*(?P<m>\d{1,2})\s*[-/.月]\s*(?P<d>\d{1,2})日?"
    ),
    re.compile(
        r"(?P<n>[A-Za-z]{3,9})\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y>\d{4})"
    ),
    re.compile(
        r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?P<n>[A-Za-z]{3,9})\.?,?\s+(?P<y>\d{4})"
    ),
    re.compile(r"(?P<y>\d{4})\s*[-/.年]\s*(?P<m>\d{1,2})月?"),
    re.compile(r"(?P<n>[A-Za-z]{3,9})\.?,?\s+(?P<y>\d{4})"),
    re.compile(r"(?P<y>\d{4})年?"),
)
_STATUS = {
    **dict.fromkeys(
        (
            "已发表",
            "发表",
            "已出版",
            "已刊出",
            "已见刊",
            "见刊",
            "published",
            "publishedonline",
        ),
        "published",
    ),
    **dict.fromkeys(("已录用", "录用", "已接收", "accepted", "inpress"), "accepted"),
}
_AUTHOR_NUMBER = re.compile(
    r"(?:^|(?<=[\s,，;；、]))(\d{1,3})[.、．)）][ \t]*(?=[^\d\s])"
)


def nfkc(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split())


def label_key(label: str) -> str:
    text = re.sub(r"[\s_.*:,-]+", "", unicodedata.normalize("NFKC", label).casefold())
    return text


def _pairs(fields: dict[str, str]) -> dict[str, str]:
    return {
        label_key(alias): field
        for field, aliases in fields.items()
        for alias in aliases.split("|")
    }


IGNORED = frozenset(label_key(label) for label in _IGNORED.split("|"))
IDENTITY_KEYS = _pairs(IDENTITY)
KIND_KEYS: dict[Kind, dict[str, str]] = {
    kind: _pairs(fields) for kind, fields in LABELS.items()
}


def _exclusive() -> dict[str, Kind]:
    owners: dict[str, set[Kind]] = {}
    for kind, keys in KIND_KEYS.items():
        if kind != "acceptance":
            for key in keys:
                owners.setdefault(key, set()).add(kind)
    generic = {label_key(label) for label in _GENERIC}
    return {
        key: next(iter(kinds))
        for key, kinds in owners.items()
        if len(kinds) == 1 and key not in generic and key not in IDENTITY_KEYS
    }


EXCLUSIVE = _exclusive()


def field_for(kind: Kind, label: str) -> str | None:
    """Return a field, an empty string for a known unrelated label, or None."""
    key = label_key(label)
    if key not in KIND_KEYS[kind] and key not in IDENTITY_KEYS and key not in IGNORED:
        key = re.sub(r"[(\[][^()\[\]]{0,20}[)\]]$", "", key)
    if key in KIND_KEYS[kind]:
        return KIND_KEYS[kind][key]
    if key in IDENTITY_KEYS:
        return IDENTITY_KEYS[key]
    return "" if key in IGNORED else None


def _spaced(label: str) -> str:
    if label.isascii():
        return r"[ \t]+".join(re.escape(word) for word in label.split())
    return r"[ \t\u3000]*".join(re.escape(char) for char in label)


@lru_cache(maxsize=16)
def inline_labels(kind: Kind) -> re.Pattern[str]:
    labels = {
        alias
        for text in (*LABELS[kind].values(), *IDENTITY.values(), _IGNORED)
        for alias in text.split("|")
    }
    choices = "|".join(_spaced(item) for item in sorted(labels, key=len, reverse=True))
    return re.compile(
        rf"(?<![^\s，,；;。|（(\[【])(?P<label>{choices})"
        r"(?:[（(][^（）()\n]{0,20}[)）])?\.?[ \t\u3000]*[:：][ \t\u3000]*",
        re.IGNORECASE,
    )


def kind_value(value: str) -> Kind | None:
    """Map an explicit material type cell. None means the cell is not a material type."""
    text = nfkc(value).casefold()
    for kind, pattern in _KIND_VALUES:
        if re.fullmatch(pattern, text):
            return kind
    return "unknown" if _UNSUPPORTED.search(text) else None


def person(value: str) -> str:
    """Return a cleaned personal name, or an empty string."""
    text = re.sub(r"[（(][^（）()]*[)）]", "", value).strip(" \t\u3000,，;；。.、*")
    text = re.sub(r"(?:同学|老师)$", "", text).strip()
    compact = re.sub(r"[ \t\u3000]+", "", text)
    if re.fullmatch(r"[\u3400-\u9fff]{1,8}(?:[·•・][\u3400-\u9fff]{1,12})*", compact):
        return compact if len(compact) >= 2 else ""
    if re.fullmatch(r"[A-Za-zÀ-ɏ][A-Za-zÀ-ɏ'’.\-, ]{1,79}", text):
        return " ".join(text.split())
    return ""


def likely_person(value: str) -> bool:
    text = value.strip()
    if re.fullmatch(r"[\u3400-\u9fff]{2,4}", text):
        return text[0] in SURNAMES
    return _LATIN_NAME.fullmatch(text) is not None


def _people(raw: str, strict: bool) -> list[str]:
    comma = "" if raw.isascii() else ","
    parts = [part for part in re.split(rf"[\n、，;；{comma}]+", raw) if part.strip()]
    found: list[str] = []
    for part in parts:
        name = person(part)
        if not name or (found and not strict and not likely_person(name)):
            return [] if strict else found
        found.append(name)
    return found


def author_list(raw: str) -> tuple[list[str], str | None]:
    """Split a labeled byline without changing the order printed in the original."""
    text = raw.strip().strip("。")
    problem = None
    shortened = re.sub(
        r"(?:[,，、;；\s]*(?:等人?|et\s+al\.?))$", "", text, flags=re.IGNORECASE
    )
    if shortened != text:
        text, problem = shortened, "作者列表不完整，请补充全部作者"
    numbers = [int(match[1]) for match in _AUTHOR_NUMBER.finditer(text)]
    if numbers:
        if numbers != list(range(1, len(numbers) + 1)):
            return [], "作者序号不连续，请核对署名顺序"
        text = _AUTHOR_NUMBER.sub("\n", text)
    text = re.sub(r"\s+(?:and|&)\s+", "\n", text, flags=re.IGNORECASE)
    if re.search(r"[;；]", text) and text.isascii():
        parts = [part for part in re.split(r"[;\n]+", text) if part.strip()]
    else:
        words = text.split()
        if len(words) > 1 and all(
            re.fullmatch(r"[\u3400-\u9fff]{2,4}", word) for word in words
        ):
            parts = words
        else:
            parts = names(text)
    authors: list[str] = []
    for part in parts:
        author = re.sub(r"[（(][^（）()]*[)）]", "", part)
        author = re.sub(r"^(?:and|&)\s+", "", author.strip(), flags=re.IGNORECASE)
        author = re.sub(r"[\d\s*†‡§#✉¹²³⁴-⁹]+$", "", author).strip()
        if not author:
            continue
        author = person(author)
        if not author:
            return [], "作者列表格式不明确，请核对署名顺序"
        authors.append(author)
    return authors, problem


def iso_date(raw: str) -> str | None:
    text = re.sub(r"[T ]00:00:00(?:\.0+)?$", "", nfkc(raw))
    for pattern in _DATES:
        match = pattern.match(text)
        if not match or re.match(r"\s*[-/.~至到\d月]\s*\d?", text[match.end() :]):
            continue
        parts = match.groupdict()
        month = parts.get("m") or _MONTHS.get((parts.get("n") or "")[:3].casefold())
        if parts.get("n") and not month:
            continue
        year, day = int(parts["y"]), parts.get("d")
        if not 1900 <= year <= 2100:
            return None
        try:
            exact = date(year, int(month or 1), int(day or 1))
        except ValueError:
            return None
        return exact.isoformat()[: 10 if day else 7 if month else 4]
    return None


def clean_value(
    field: str, raw: str, strict: bool = True
) -> tuple[str | None, str | None]:
    """Return a checked value and any reason the printed value needs review.

    A table cell is strict. Prose may continue after an identifier or a name.
    """
    text = raw.strip()
    if not text or MISSING.fullmatch(text):
        return None, None
    if text.startswith("=") or "\x00" in text:
        return None, "字段含公式或无效字符，请核对原件"
    if field not in SECTIONS and len(text) > MAX_SHORT:
        return None, "字段内容过长，请核对原件"
    if field == "student_number":
        source = nfkc(text[:MAX_SHORT]).strip("。.()（）")
        if not strict:
            leading = _NUMBER_LIST.match(source)
            source = leading[0] if leading else ""
        numbers = re.split(r"[、,，;；/\s]+", source)
        if not all(_NUMBER.fullmatch(number) for number in numbers):
            numbers = []
        return (
            ("、".join(numbers), None)
            if numbers
            else (None, "学号格式无效，请核对原件")
        )
    if field == "name":
        people = _people(text, strict)
        return (
            ("、".join(people), None)
            if people
            else (None, "姓名格式不明确，请核对原件")
        )
    if field == "authors":
        authors, problem = author_list(text)
        return ("、".join(authors) or None), problem
    if field == "doi":
        value = doi(nfkc(text))
        return (value, None) if value else (None, "DOI 格式无效，请核对原件")
    if field == "date" or field.endswith("_date"):
        value = iso_date(text)
        return (value, None) if value else (None, "日期格式不明确，请核对原件")
    if field == "publication_status":
        value = _STATUS.get(label_key(text))
        return (
            (value, None) if value else (None, "论文未注明已录用或已发表，请核对状态")
        )
    if field in SECTIONS:
        return (text, None) if len(text) <= 8000 else (None, "正文栏目过长，请核对原件")
    value = " ".join(text.split())
    limit = 500 if field in ("title", "course") else 300
    return (value, None) if len(value) <= limit else (None, "字段内容过长，请核对原件")
