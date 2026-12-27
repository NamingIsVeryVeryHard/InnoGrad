import csv
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from xml.sax.saxutils import escape
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

from app.intake.batches_parsing import Original, parse_original
from app.intake.contracts import Material
from app.intake.portfolio_extract import extract_documents
from app.intake.portfolio_types import Document
from app.intake.storage import CSV, DOCX, PDF, XLSX
from app.materials.parsing import AttachmentText

ORIGINAL = "00000000-0000-4000-8000-000000000001"


def _material(
    *texts: str, name: str = "file.docx", confidence: float | None = None
) -> Material:
    image = confidence is not None
    blocks = [
        AttachmentText(
            text=text,
            page_number=1 if image else None,
            paragraph_id=None if image else f"p-{index}",
            file_id="f1",
            parser="rapidocr" if image else None,
            ocr_confidence=confidence,
        )
        for index, text in enumerate(texts, 1)
    ]
    return Material(
        "f1", name, "image/png" if image else DOCX, "f1", "0" * 64, 1, blocks
    )


def _table(*rows: list[str], sheet: str | None = None) -> Material:
    blocks: list[AttachmentText] = []
    for number, row in enumerate(rows, 1):
        output = StringIO()
        csv.writer(output).writerow(row)
        blocks.append(
            AttachmentText(
                text=output.getvalue().rstrip("\r\n"),
                page_number=None,
                paragraph_id=f"{sheet}!{number}" if sheet else f"row:{number}",
                file_id="f1",
                parser="csv",
            )
        )
    return Material("f1", "论文.csv", CSV, "f1", "0" * 64, 1, blocks)


def _parsed(tmp_path: Path, data: bytes, media_type: str) -> Material:
    (tmp_path / ORIGINAL).write_bytes(data)
    return parse_original(
        tmp_path,
        Original(
            "f1",
            "misleading-获奖证书",
            media_type,
            ORIGINAL,
            sha256(data).hexdigest(),
            len(data),
            None,
        ),
    )


def _docx(*paragraphs: str) -> bytes:
    body = "".join(f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paragraphs)
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
        )
    return output.getvalue()


def _pdf(*lines: str) -> bytes:
    chars = sorted(set("".join(lines)))
    cmap = (
        "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        "1 begincodespacerange <0000> <FFFF> endcodespacerange\n"
        + "".join(
            f"1 beginbfchar <{ord(c):04X}> <{ord(c):04X}> endbfchar\n" for c in chars
        )
        + "endcmap end end"
    ).encode()
    content = "BT /F1 10 Tf 40 800 Td 16 TL\n" + "".join(
        f"<{''.join(f'{ord(c):04X}' for c in line)}> Tj T*\n" for line in lines
    )
    page = (content + "ET").encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        (
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 850]/Contents 4 0 R"
            b"/Resources<</Font<</F1 5 0 R>>>>>>"
        ),
        b"<</Length %d>>stream\n%s\nendstream" % (len(page), page),
        (
            b"<</Type/Font/Subtype/Type0/BaseFont/Test/Encoding/Identity-H"
            b"/DescendantFonts[6 0 R]/ToUnicode 7 0 R>>"
        ),
        (
            b"<</Type/Font/Subtype/CIDFontType2/BaseFont/Test/DW 1000"
            b"/CIDSystemInfo<</Registry(Adobe)/Ordering(Identity)/Supplement 0>>>>"
        ),
        b"<</Length %d>>stream\n%s\nendstream" % (len(cmap), cmap),
    ]
    data = b"%PDF-1.7\n"
    offsets: list[int] = []
    for number, item in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj%s\nendobj\n" % (number, item)
    start = len(data)
    data += b"xref\n0 8\n0000000000 65535 f \n"
    data += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return data + b"trailer<</Size 8/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % start


def _one(material: Material) -> Document:
    documents = extract_documents(material)
    assert len(documents) == 1
    _grounded(material, documents)
    return documents[0]


def _grounded(material: Material, documents: list[Document]) -> None:
    for document in documents:
        assert document.title.strip()
        assert set(document.fields) <= {item.field for item in document.evidence}
        for item in document.evidence:
            assert any(
                item.quote
                and item.quote in block.text
                and item.paragraph_id == block.paragraph_id
                and item.page_number == block.page_number
                for block in material.blocks
            ), item


CASES: list[tuple[str, list[str], dict[str, str]]] = [
    (
        "paper",
        [
            "论文题目：图学习: 方法与应用",
            "作者：王五1,2，张三2*，李四1",
            "期刊：计算机学报",
            "DOI：10.1234/ABC.5",
            "发表日期：2024年5月1日",
            "学号：2023001",
            "姓名：张三",
            "参考文献",
            "DOI: 10.9999/other",
        ],
        {
            "title": "图学习: 方法与应用",
            "authors": "王五、张三、李四",
            "journal": "计算机学报",
            "doi": "10.1234/abc.5",
            "publication_date": "2024-05-01",
            "publication_status": "published",
            "student_number": "2023001",
            "name": "张三",
        },
    ),
    (
        "acceptance",
        [
            "录用通知",
            "作者：李四、张三",
            "您的论文《可信图学习研究》已被《软件学报》正式录用。",
            "录用日期：2024-03-02",
        ],
        {
            "title": "可信图学习研究",
            "authors": "李四、张三",
            "journal": "软件学报",
            "acceptance_date": "2024-03-02",
            "publication_status": "accepted",
        },
    ),
    (
        "acceptance",
        [
            "Letter of Acceptance",
            "Authors: Jane Doe, John Smith and Li Wei",
            (
                'We are pleased to inform you that your paper "Safe Graphs" has been '
                "accepted for publication in the Journal of Testing."
            ),
            "Acceptance date: March 2, 2024",
        ],
        {
            "title": "Safe Graphs",
            "authors": "Jane Doe、John Smith、Li Wei",
            "journal": "Journal of Testing",
            "acceptance_date": "2024-03-02",
            "publication_status": "accepted",
        },
    ),
    (
        "resume",
        [
            "个人简历",
            "姓名：张三  性别：男  学号：2023001",
            "教育背景",
            "2019-2023 某大学 专业：数学",
            "科研经历",
            "图学习项目，负责实验",
            "实习经历",
            "某公司算法实习",
            "专业技能",
            "Python、SQL",
            "自我评价",
            "认真负责",
        ],
        {
            "name": "张三",
            "student_number": "2023001",
            "education": "2019-2023 某大学 专业：数学",
            "research": "图学习项目，负责实验",
            "internships": "某公司算法实习",
            "skills": "Python、SQL",
        },
    ),
    (
        "proposal",
        [
            "某大学硕士研究生开题报告",
            "姓名",
            "张三",
            "学号",
            "2023001",
            "论文题目",
            "图学习研究",
            "研究方向",
            "机器学习",
            "一、研究内容",
            "研究图结构。",
            "评估稳健性。",
            "二、研究方法",
            "对照实验。",
            "三、进度安排",
            "2025年完成。",
        ],
        {
            "name": "张三",
            "student_number": "2023001",
            "title": "图学习研究",
            "direction": "机器学习",
            "content": "研究图结构。\n评估稳健性。",
            "methods": "对照实验。",
        },
    ),
    (
        "progress",
        [
            "Progress Report",
            "Name: Jane Doe Student ID: S2023001",
            "Progress: Built the dataset.",
            "Results",
            "One prototype.",
            "Problems",
            "Limited data.",
            "Next Steps",
            "Run the evaluation.",
        ],
        {
            "name": "Jane Doe",
            "student_number": "S2023001",
            "progress": "Built the dataset.",
            "results": "One prototype.",
            "problems": "Limited data.",
            "plan": "Run the evaluation.",
        },
    ),
    (
        "practice",
        [
            "实习证明",
            "学生姓名：张三",
            "实习单位：某某公司",
            "实习时间：2024年7月1日至2024年8月31日",
            "实习内容：数据分析",
            "实习成果：完成报告",
        ],
        {
            "name": "张三",
            "organization": "某某公司",
            "period": "2024年7月1日至2024年8月31日",
            "content": "数据分析",
            "results": "完成报告",
        },
    ),
    (
        "award",
        [
            "获奖证书",
            "张三同学：",
            "在“全国研究生数学建模竞赛”中荣获一等奖。",
            "证书编号：A-2024-01",
            "颁发单位：竞赛组委会",
            "2024年5月1日",
        ],
        {
            "name": "张三",
            "title": "全国研究生数学建模竞赛",
            "level": "一等奖",
            "certificate_number": "A-2024-01",
            "issuer": "竞赛组委会",
            "date": "2024-05-01",
        },
    ),
    (
        "roster",
        ["学籍证明", "姓名：张三", "学号：2023001", "学位：硕士", "年级：2023级"],
        {
            "name": "张三",
            "student_number": "2023001",
            "degree": "硕士",
            "year": "2023级",
        },
    ),
]


@pytest.mark.parametrize(("kind", "lines", "expected"), CASES)
@pytest.mark.parametrize("media_type", [DOCX, PDF])
def test_original_documents(
    tmp_path: Path,
    kind: str,
    lines: list[str],
    expected: dict[str, str],
    media_type: str,
) -> None:
    data = _docx(*lines) if media_type == DOCX else _pdf(*lines)
    result = _one(_parsed(tmp_path, data, media_type))
    assert (result.kind, result.fields, result.problem) == (kind, expected, None)


@pytest.mark.parametrize("media_type", [DOCX, PDF])
def test_transcript_has_one_document_per_course(
    tmp_path: Path, media_type: str
) -> None:
    head = ["某大学研究生成绩单", "姓名：张三", "学号：2023001"]
    rows = [
        ["课程名称", "学分", "成绩", "学期"],
        ["矩阵论", "3", "95", "2023秋"],
        ["Machine Learning", "2.0", "优秀", "2024春"],
    ]
    if media_type == DOCX:
        data = _docx(*head, *(cell for row in rows for cell in row), "平均绩点：3.9")
    else:
        data = _pdf(*head, *(" ".join(row) for row in rows), "平均绩点：3.9")
    material = _parsed(tmp_path, data, media_type)
    documents = extract_documents(material)
    _grounded(material, documents)
    owner = {"name": "张三", "student_number": "2023001"}
    assert [item.fields for item in documents] == [
        {**owner, "course": "矩阵论", "credits": "3", "grade": "95", "term": "2023秋"},
        {
            **owner,
            "course": "Machine Learning",
            "credits": "2.0",
            "grade": "优秀",
            "term": "2024春",
        },
    ]
    assert all(item.problem is None for item in documents)


def test_transcript_stops_at_a_missing_cell() -> None:
    material = _material(
        "成绩单", "姓名：张三", "课程", "学分", "成绩",
        "矩阵论", "3", "95", "英语", "2", "数据库", "3", "90",
    )  # fmt: skip
    documents = extract_documents(material)
    _grounded(material, documents)
    assert [item.kind for item in documents] == ["transcript", "unknown"]
    assert documents[0].fields["course"] == "矩阵论"
    assert "course" not in documents[1].fields
    assert documents[1].problem


def test_xlsx_rows_use_their_own_kind_and_position(tmp_path: Path) -> None:
    book = Workbook()
    sheet = book.worksheets[0]
    sheet.title = "成果"
    for row in (
        ["2024 年研究生成果汇总"],
        ["材料类型", "学号", "姓名", "名称", "作者", "课程", "成绩", "获奖等级"],
        ["论文", 2023001, "张三", '图学习"新"方法', "李四；张三", None, None, None],
        ["获奖", 2023001, "张三", "数学建模竞赛", None, None, None, "一等奖"],
        ["成绩", 2023002, "李四", None, None, "矩阵论", 95, None],
        ["专利", 2023002, "李四", "一种装置", None, None, None, None],
    ):
        sheet.append(row)
    second = book.create_sheet("名单")
    for row in (["学号", "姓名", "专业", "备注"], [2023003, "王五", "数学", ""]):
        second.append(row)
    output = BytesIO()
    book.save(output)
    material = _parsed(tmp_path, output.getvalue(), XLSX)
    documents = extract_documents(material)
    _grounded(material, documents)
    assert [item.kind for item in documents] == [
        "paper", "award", "transcript", "unknown", "roster",
    ]  # fmt: skip
    assert documents[0].fields["authors"] == "李四、张三"
    assert documents[0].title == '图学习"新"方法'
    assert documents[2].fields["grade"] == "95"
    assert documents[3].problem
    assert {(item.sheet, item.row) for item in documents[1].evidence} == {("成果", 4)}
    assert documents[4].fields == {
        "student_number": "2023003",
        "name": "王五",
        "major": "数学",
    }


def test_table_without_supported_evidence_is_not_guessed() -> None:
    wide = extract_documents(
        _table(["学号", "姓名", "高等数学", "英语"], ["2023001", "张三", "95", "90"])
    )
    assert [item.kind for item in wide] == ["unknown"]
    assert wide[0].problem
    assert wide[0].fields == {"student_number": "2023001", "name": "张三"}
    plain = extract_documents(_table(["甲", "乙"], ["1", "2"], ["3", "4"]))
    assert len(plain) == 1
    assert plain[0].kind == "unknown"


def test_table_reports_conflicts_and_invalid_cells() -> None:
    documents = extract_documents(
        _table(
            ["学号", "姓名", "论文题目", "标题", "DOI", "发表日期"],
            ["2.02E+09", "张三", "甲题", "乙题", "10.1234/a", "2024/5"],
            ["2023001、2023002", "张三、李四", "甲题", "", "bad", "2024-05-01"],
        )
    )
    assert "title" not in documents[0].fields
    assert "student_number" not in documents[0].fields
    assert documents[0].fields["publication_date"] == "2024-05"
    assert documents[0].problem and "多个不同值" in documents[0].problem
    assert documents[1].fields["student_number"] == "2023001、2023002"
    assert documents[1].fields["name"] == "张三、李四"
    assert documents[1].problem and "DOI" in documents[1].problem


@pytest.mark.parametrize(
    "lines",
    [
        ("课堂笔记", "这一页没有材料标识。"),
        ("发明专利证书", "发明人：张三"),
        ("录用结果通知", "很遗憾，您的论文《甲》未被录用。"),
        ("开题报告", "中期考核报告", "姓名：张三"),
        ("高校学生成绩单识别研究", "本文讨论识别方法。"),
    ],
)
def test_unknown_material_keeps_evidence(lines: tuple[str, ...]) -> None:
    result = _one(_material(*lines, name="张三-2023001-获奖证书.docx"))
    assert result.kind == "unknown"
    assert result.problem
    assert result.evidence
    assert "student_number" not in result.fields


def test_unlabeled_paper_front_page() -> None:
    result = _one(
        _material(
            "Journal of Testing, Vol. 3",
            "Reliable Graph Learning",
            "Jane Doe1, John Smith2*",
            "1 Department of Computing, Example University",
            "Abstract",
            "We test graphs.",
            "Keywords: graphs",
        )
    )
    assert result.kind == "paper"
    assert result.fields == {
        "title": "Reliable Graph Learning",
        "authors": "Jane Doe、John Smith",
    }


@pytest.mark.parametrize(
    "authors", ["张三、李四等", "1. 张三 3. 李四", "Jane Doe, John Smith et al."]
)
def test_incomplete_author_order_needs_review(authors: str) -> None:
    result = _one(_material("论文题目：甲乙研究", f"作者：{authors}", "期刊：某学报"))
    assert result.kind == "paper"
    assert result.problem


def test_numbered_authors_keep_printed_order() -> None:
    result = _one(
        _material("论文题目：甲乙研究", "作者：", "1. 李四", "2. 张三", "期刊：某学报")
    )
    assert result.fields["authors"] == "李四、张三"
    assert result.problem is None


def test_conflicting_titles_and_students_need_review() -> None:
    paper = _one(_material("论文题目：甲研究", "论文题目：乙研究", "作者：张三"))
    assert "title" not in paper.fields
    assert paper.problem and "多个不同值" in paper.problem
    resume = _one(_material("个人简历", "姓名：张三", "姓名：李四", "技能", "SQL"))
    assert resume.fields["name"] == "张三、李四"
    assert resume.problem and "多名学生" in resume.problem


def test_supervisor_and_empty_cells_do_not_become_student_fields() -> None:
    result = _one(
        _material(
            "学籍信息表",
            "导师姓名：李四",
            "Supervisor Name: Wang Wu",
            "姓名",
            "张三",
            "专业",
            "导师",
            "李四",
            "学号",
            "2023001",
        )
    )
    assert result.fields == {"name": "张三", "student_number": "2023001"}


def test_ocr_identity_is_weak_and_low_confidence_needs_review() -> None:
    text = "荣誉证书\n张三同学：\n荣获2024年国家奖学金\n证书编号：123"
    clear = _one(_material(text, confidence=0.95))
    assert (clear.kind, clear.weak_identity, clear.problem) == ("award", True, None)
    assert clear.title == "2024年国家奖学金"
    assert "OCR" in (_one(_material(text, confidence=0.5)).problem or "")


def test_certificate_prose_identifies_a_student_weakly() -> None:
    result = _one(
        _material(
            "实习证明",
            "兹证明某大学学生张三（学号：2023001）于2024年7月1日至2024年8月31日"
            "在某某科技公司实习。",
        )
    )
    assert result.weak_identity
    assert result.fields == {
        "name": "张三",
        "student_number": "2023001",
        "organization": "某某科技公司",
        "period": "2024年7月1日至2024年8月31日",
    }


def test_long_whitespace_stays_linear() -> None:
    result = _one(_material(" " * 200_000 + "x", "姓名" + " " * 200_000 + "x"))
    assert result.kind == "unknown"


def test_conditional_acceptance_has_no_status() -> None:
    result = _one(_material("录用通知", "您的论文《甲乙研究》经修改后再审。"))
    assert "publication_status" not in result.fields
    assert result.problem


def test_large_material_is_bounded_and_reported() -> None:
    result = _one(_material("开题报告", "论文题目：甲研究", *(["正文内容"] * 6000)))
    assert result.fields["title"] == "甲研究"
    assert result.problem and "上限" in result.problem


def test_english_transcript_splits_multiword_columns() -> None:
    documents = extract_documents(
        _material(
            "Academic Transcript\nName: Jane Doe\nCourse Credits Grade Term\n"
            "Matrix Theory 3 A Fall 2023\nGPA: 3.9"
        )
    )
    assert [item.fields for item in documents] == [
        {
            "name": "Jane Doe",
            "course": "Matrix Theory",
            "credits": "3",
            "grade": "A",
            "term": "Fall 2023",
        }
    ]
