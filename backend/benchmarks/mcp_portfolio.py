"""Accept a synthetic portfolio through real Pi MCP calls and an isolated SQLite DB.

From backend, run `.venv/bin/python -m benchmarks.mcp_portfolio` with the
DeepSeek model configured for Pi (same PI_MODEL setting as benchmarks.mcp_pi).
Use `--fixtures-only` to check the deterministic documents without services or Pi.
"""

import argparse
import csv
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
from zipfile import ZipFile

import httpx
from pydantic import BaseModel, TypeAdapter
from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import Idempotency, Submission, User, connect
from app.intake.batches import IntakeFile, IntakeItem, IntakeJob, IntakeUpload
from app.intake.portfolio_db import PortfolioContribution, PortfolioProfileEffect
from app.intake.portfolio_types import Citation, Kind, Proposal
from app.intake.students import (
    PROFILE_FIELDS,
    CreateStudent,
    StudentRecord,
    create_record,
)
from app.mcp.contracts import Context
from app.seed import seed
from app.seed_scenarios import docx_bytes
from benchmarks.mcp_pi import (
    BACKEND,
    MODEL,
    RESPONSE,
    _login,  # pyright: ignore[reportPrivateUsage]
    call_tool,
    pi,
    server,
    tool_result,
)

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
CSV = "text/csv"
DEFAULT_SEED = 762026
START_KEY = "portfolio-acceptance-start"
APPLY_KEY = "portfolio-acceptance-apply"
ROLLBACK_KEY = "portfolio-acceptance-rollback"
NAMES = (
    "林晨",
    "林晨",
    "顾宁",
    "唐遥",
    "许澈",
    "沈文",
    "赵杉",
    "陈启",
    "江黎",
    "程乐",
    "苏岩",
    "梁雁",
    "周禾",
    "陆舟",
    "冯岳",
    "戴兰",
    "王晓",
    "吴晴",
    "徐青",
    "刘祺",
    "郭雨",
    "韩涛",
    "李新",
    "白山",
    "蔡雪",
    "张玥",
    "黄莉",
    "余思",
    "何安",
    "方原",
)
LABELS = {
    "name": "姓名",
    "student_number": "学号",
    "degree": "学位",
    "year": "入学年份",
    "major": "专业",
    "direction": "研究方向",
    "stage": "培养阶段",
    "title": "题目",
    "doi": "DOI",
    "authors": "作者",
    "journal": "期刊",
    "publication_status": "发表状态",
    "publication_date": "发表日期",
    "acceptance_date": "录用日期",
    "education": "教育经历",
    "research": "科研经历",
    "internships": "实习经历",
    "skills": "技能",
    "content": "研究内容",
    "methods": "研究方法",
    "progress": "研究进展",
    "results": "成果",
    "problems": "存在问题",
    "plan": "下一步计划",
    "organization": "实践单位",
    "period": "实践时间",
    "level": "获奖级别",
    "date": "获奖日期",
    "issuer": "颁发单位",
    "certificate_number": "证书编号",
    "course": "课程名称",
    "grade": "成绩",
    "credits": "学分",
    "term": "学期",
}


@dataclass(frozen=True)
class StudentFixture:
    number: str
    name: str
    profile: dict[str, str]
    existing: bool

    @property
    def identity(self) -> dict[str, str]:
        return {"student_number": self.number, "name": self.name}


@dataclass(frozen=True)
class Upload:
    name: str
    mime: str
    data: bytes
    kind: Kind
    text: tuple[str, ...]


@dataclass(frozen=True)
class ExpectedItem:
    kind: Kind
    title: str
    fields: dict[str, str]
    owners: tuple[tuple[str, int | None], ...]
    sources: tuple[str, ...]


@dataclass(frozen=True)
class Fixtures:
    students: list[StudentFixture]
    files: list[Upload]
    expected: list[ExpectedItem]
    ambiguous: Upload
    coauthored: tuple[Upload, Upload]
    conflict: Upload


class SourceRef(Citation):
    file_id: str


class PortfolioItem(BaseModel):
    record_id: str
    kind: Kind
    title: str
    fields: dict[str, str]
    author_order: int | None
    evidence: list[SourceRef]


class PortfolioPage(BaseModel):
    student: dict[str, object]
    items: list[PortfolioItem]
    next_offset: int | None


def _pdf(lines: tuple[str, ...]) -> bytes:
    commands = " T* ".join(f"<{line.encode('utf-16-be').hex()}> Tj" for line in lines)
    stream = f"BT /F1 12 Tf 36 760 Td 20 TL {commands} ET".encode("ascii")
    objects = (
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 6 0 R >>"
        ),
        (
            b"<< /Type /Font /Subtype /Type0 /BaseFont /STSong-Light "
            b"/Encoding /UniGB-UCS2-H /DescendantFonts [5 0 R] >>"
        ),
        (
            b"<< /Type /Font /Subtype /CIDFontType0 /BaseFont /STSong-Light "
            b"/CIDSystemInfo << /Registry (Adobe) /Ordering (GB1) /Supplement 4 >> /DW 1000 >>"
        ),
        f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
        + stream
        + b"\nendstream",
    )
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(pdf)


def _docx(title: str, fields: dict[str, str]) -> bytes:
    with ZipFile(BytesIO(docx_bytes(title, fields))) as original:
        result = BytesIO()
        with ZipFile(result, "w") as normalized:
            for name in original.namelist():
                info = original.getinfo(name)
                info.date_time = (2026, 1, 1, 0, 0, 0)
                normalized.writestr(info, original.read(name))
        return result.getvalue()


def _fixture(seed_value: int) -> Fixtures:
    rng = Random(seed_value)
    students = [
        StudentFixture(
            str(260100 + index),
            name,
            {
                "year": "2024",
                "degree": "硕士",
                "major": "教育技术学",
                "direction": f"合成学习分析方向{index:02d}",
                "stage": "论文研究",
            },
            index <= 24,
        )
        for index, name in enumerate(NAMES, 1)
    ]
    files: list[Upload] = []
    expected: list[ExpectedItem] = []

    def filename(extension: str) -> str:
        return f"{rng.getrandbits(96):024x}.{extension}"

    def document(kind: Kind, heading: str, fields: dict[str, str], mime: str) -> Upload:
        labels = {
            (
                "实践内容" if kind == "practice" and key == "content" else LABELS[key]
            ): val
            for key, val in fields.items()
        }
        lines = (heading, *(f"{key}：{val}" for key, val in labels.items()))
        if mime == PDF:
            item = Upload(filename("pdf"), mime, _pdf(lines), kind, lines)
        else:
            item = Upload(filename("docx"), mime, _docx(heading, labels), kind, lines)
        files.append(item)
        return item

    def roster(rows: list[dict[str, str]]) -> Upload:
        output = StringIO(newline="")
        writer = csv.writer(output)
        keys = ("student_number", "name", *PROFILE_FIELDS)
        writer.writerow(LABELS[key] for key in keys)
        writer.writerows([row.get(key, "") for key in keys] for row in rows)
        body = output.getvalue()
        item = Upload(
            filename("csv"),
            CSV,
            body.encode("utf-8-sig"),
            "roster",
            tuple(body.splitlines()),
        )
        files.append(item)
        return item

    first, second, third, fourth = students[:4]
    roster(
        [
            {
                **student.identity,
                **student.profile,
                **({"major": ""} if student == fourth else {}),
            }
            for student in students
        ]
    )
    conflict = roster([{**fourth.identity, "major": "冲突样本专业"}])
    for index, student in enumerate(students, 1):
        suffix = f"{index:02d}"
        cases: list[tuple[Kind, str, str, dict[str, str]]] = [
            (
                "paper",
                "学术论文",
                f"合成课堂反馈研究{suffix}",
                {
                    "authors": student.name,
                    "doi": f"10.1234/innograd.synthetic.{suffix}",
                    "journal": "合成教育技术期刊",
                    "publication_status": "published",
                    "publication_date": "2026-03-12",
                },
            ),
            (
                "resume",
                "个人简历",
                f"{student.name}的个人简历",
                {
                    "education": "合成大学教育技术学硕士",
                    "research": "参与课堂反馈数据标注",
                    "internships": "在模拟图书馆开发检索页面",
                    "skills": "Python与SQL",
                },
            ),
            (
                "proposal",
                "开题报告",
                f"合成课堂学习互动开题{suffix}",
                {
                    "direction": "智能教育",
                    "content": "分析合成课堂互动日志",
                    "methods": "分层抽样和对照实验",
                },
            ),
            (
                "progress",
                "中期报告",
                f"合成课堂互动中期报告{suffix}",
                {
                    "progress": "已完成模拟样本标注",
                    "results": "交付第一版合成语料",
                    "problems": "模拟样本分布不均衡",
                    "plan": "补充长尾模拟样本",
                },
            ),
            (
                "practice",
                "实践报告",
                f"合成社区教育实践{suffix}",
                {
                    "organization": "模拟社区学习中心",
                    "period": "2026-04-01至2026-04-15",
                    "content": "设计模拟课程资料",
                    "results": "完成两份合成教学手册",
                },
            ),
            (
                "award",
                "获奖证书",
                f"合成教育设计竞赛奖{suffix}",
                {
                    "level": "校级",
                    "date": "2026-06-07",
                    "issuer": "合成教育设计委员会",
                    "certificate_number": f"SYN-AWARD-{suffix}",
                },
            ),
            (
                "transcript",
                "成绩单",
                f"合成教育统计课程{suffix}",
                {
                    "course": f"合成教育统计课程{suffix}",
                    "grade": str(70 + index % 25),
                    "credits": "3",
                    "term": "2025-2026学年第二学期",
                },
            ),
        ]
        for offset in range(3):
            kind, heading, title, fields = cases[
                ((index - 1) * 3 + offset) % len(cases)
            ]
            source = document(
                kind,
                heading,
                {
                    **student.identity,
                    **({} if kind == "resume" else {"title": title}),
                    **fields,
                },
                PDF if (index + offset) % 2 else DOCX,
            )
            expected.append(
                ExpectedItem(
                    kind,
                    title,
                    fields,
                    ((student.number, 1 if kind == "paper" else None),),
                    (source.name,),
                )
            )

    ambiguous_fields = {
        "organization": "模拟教育馆",
        "period": "2026-08-01至2026-08-09",
        "content": "记录合成展教反馈",
        "results": "整理一份试验观察册",
    }
    ambiguous_title = "重名实例合成实践"
    ambiguous = document(
        "practice",
        "实践报告",
        {"name": first.name, "title": ambiguous_title, **ambiguous_fields},
        DOCX,
    )
    expected.append(
        ExpectedItem(
            "practice",
            ambiguous_title,
            ambiguous_fields,
            ((first.number, None),),
            (ambiguous.name,),
        )
    )

    shared_title = "合成协作学习证据研究"
    shared_fields = {
        "title": shared_title,
        "doi": "10.1234/innograd.synthetic.shared",
        "journal": "合成学习科学期刊",
        "authors": f"{third.name}、{second.name}",
    }
    article = document("paper", "学术论文", shared_fields, PDF)
    accepted = {"publication_status": "accepted", "acceptance_date": "2026-10-17"}
    letter = document(
        "acceptance", "论文录用通知书", {**shared_fields, **accepted}, DOCX
    )
    expected.append(
        ExpectedItem(
            "paper",
            shared_title,
            {**shared_fields, **accepted},
            ((third.number, 1), (second.number, 2)),
            (article.name, letter.name),
        )
    )

    for original in files[2:7]:
        files.append(replace(original, name=filename(original.name.rsplit(".", 1)[-1])))
    rng.shuffle(files)
    return Fixtures(students, files, expected, ambiguous, (article, letter), conflict)


def _check_fixtures(fixtures: Fixtures) -> None:
    assert len(fixtures.students) == len({s.number for s in fixtures.students}) == 30
    assert Counter(s.name for s in fixtures.students).most_common(1) == [("林晨", 2)]
    assert len(fixtures.files) == len({f.name for f in fixtures.files}) == 100
    assert len({f.data for f in fixtures.files}) == 95
    assert len(fixtures.expected) == 92
    assert {student for item in fixtures.expected for student, _ in item.owners} == {
        s.number for s in fixtures.students
    }
    assert {f.kind for f in fixtures.files} == {
        "paper",
        "acceptance",
        "resume",
        "proposal",
        "progress",
        "practice",
        "award",
        "transcript",
        "roster",
    }
    for file in fixtures.files:
        if file.mime == PDF:
            pages = PdfReader(BytesIO(file.data)).pages
            assert len(pages) == 1, file.name
            text = pages[0].extract_text().splitlines()
        elif file.mime == DOCX:
            with ZipFile(BytesIO(file.data)) as archive:
                root = ElementTree.fromstring(archive.read("word/document.xml"))
            text = [node.text or "" for node in root.iterfind(".//{*}t")]
            text.remove(
                "模拟数据 · 仅用于 InnoGrad 功能演示，不对应真实学生或真实成果。"
            )
        else:
            text = file.data.decode("utf-8-sig").splitlines()
        assert tuple(text) == file.text, (file.name, text, file.text)
    print(
        json.dumps(
            {
                "students": len(fixtures.students),
                "files": len(fixtures.files),
                "formats": Counter(f.mime for f in fixtures.files),
                "records": len(fixtures.expected),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )


MAPPINGS = TypeAdapter(list[dict[str, object]])
PROPOSALS = TypeAdapter(list[Proposal])


def _receipt(
    factory: sessionmaker[Session],
    actor: str,
    tool: str,
    key: str,
    arguments: dict[str, object] | None = None,
) -> dict[str, object]:
    with factory() as session:
        row = session.scalars(
            select(Idempotency).where(
                Idempotency.user_id == actor,
                Idempotency.operation == f"mcp/{tool}",
            )
        ).one()
        assert row.key == key, (tool, row.key, key)
        if arguments is not None:
            canonical = json.dumps(arguments, sort_keys=True, separators=(",", ":"))
            assert row.request_hash == sha256(canonical.encode()).hexdigest(), (
                tool,
                arguments,
            )
        return RESPONSE.validate_python(row.response["data"])


def _profiles(factory: sessionmaker[Session]) -> dict[str, dict[str, str | None]]:
    with factory() as session:
        assert session.scalar(select(Submission.id)) is None, (
            "Portfolio wrote a formal submission"
        )
        return {
            row.student_number: {
                "name": row.name,
                "degree": row.degree,
                "year": row.year,
                "major": row.major,
                "direction": row.direction,
                "stage": row.stage,
            }
            for row in session.scalars(select(StudentRecord))
        }


def _seed_students(
    factory: sessionmaker[Session], root: Path, fixtures: Fixtures
) -> None:
    with factory.begin() as session:
        manager = session.scalars(select(User).where(User.username == "manager")).one()
        ctx = Context(session, manager, root, "http://localhost")
        for student in fixtures.students:
            if student.existing:
                create_record(
                    ctx,
                    CreateStudent(
                        student_number=student.number,
                        name=student.name,
                        major=student.profile["major"],
                    ),
                )


def _upload_files(
    target: str, token: str, fixtures: Fixtures
) -> tuple[dict[str, str], dict[str, str]]:
    ids: dict[str, str] = {}
    digests: dict[str, str] = {}
    with httpx.Client(
        headers={"Authorization": f"Bearer {token}"}, trust_env=False, timeout=20
    ) as host:
        for file in fixtures.files:
            response = host.post(
                target, files={"file": (file.name, file.data, file.mime)}
            )
            assert response.status_code == 201, (
                file.name,
                response.status_code,
                response.text,
            )
            file_id = str(RESPONSE.validate_json(response.content)["file_id"])
            ids[file.name] = file_id
            digests[file_id] = sha256(file.data).hexdigest()
    assert len(digests) == 100, (
        "Uploading 100 different filenames must produce 100 source IDs"
    )
    return ids, digests


def _preview_checks(
    factory: sessionmaker[Session],
    client: httpx.Client,
    job_id: str,
    fixtures: Fixtures,
    ids: dict[str, str],
    digests: dict[str, str],
) -> dict[str, str]:
    receipts: list[Proposal] = []
    offset = 0
    while True:
        page = call_tool(
            client, "preview_import", job_id=job_id, offset=offset, limit=19
        )
        receipts.extend(PROPOSALS.validate_python(page["items"]))
        next_offset = page["next_offset"]
        if next_offset is None:
            break
        assert isinstance(next_offset, int) and offset < next_offset <= 129, next_offset
        offset = next_offset
    assert len(receipts) == len({item.key for item in receipts}) == 129
    by_file: dict[str, list[Proposal]] = defaultdict(list)
    sources = {ids[file.name]: file for file in fixtures.files}
    for item in receipts:
        by_file[item.file_id].append(item)
        source = sources[item.file_id]
        assert item.sha256 == digests[item.file_id], item.key
        assert item.kind == source.kind, (
            source.name,
            source.kind,
            item.kind,
            item.reason,
        )
        assert item.evidence, item.key
        for citation in item.evidence:
            quote = " ".join(citation.quote.split())
            assert quote and quote in " ".join(" ".join(source.text).split()), (
                source.name,
                citation,
            )
            if source.mime == PDF:
                assert citation.page_number == 1, (source.name, citation)
            else:
                assert citation.paragraph_id or citation.row is not None, (
                    source.name,
                    citation,
                )
    assert set(by_file) == set(digests)
    with factory() as session:
        stored = session.scalars(
            select(IntakeItem).where(IntakeItem.job_id == job_id)
        ).all()
        assert {row.key: Proposal.model_validate(row.data) for row in stored} == {
            item.key: item for item in receipts
        }
        assert session.scalar(select(PortfolioContribution.id).limit(1)) is None
        assert session.scalar(select(PortfolioProfileEffect.id).limit(1)) is None
    review_sources = (fixtures.ambiguous, *fixtures.coauthored, fixtures.conflict)
    cases = {source.name: by_file[ids[source.name]][0] for source in review_sources}
    reviews = {
        item.key: (item.title, item.reason)
        for item in receipts
        if item.action == "review"
    }
    assert reviews.keys() == {item.key for item in cases.values()}, reviews
    first, second, third = fixtures.students[:3]
    twins = {first.number, second.number}
    for source in (fixtures.ambiguous, *fixtures.coauthored):
        item = cases[source.name]
        expected = twins if source == fixtures.ambiguous else twins | {third.number}
        assert {
            candidate.student_number for candidate in item.candidates
        } == expected, item
        assert not item.students, item
    duplicates = Counter(item.sha256 for item in receipts if item.action == "duplicate")
    repeated = {
        digest: count - 1
        for digest, count in Counter(digests.values()).items()
        if count > 1
    }
    assert {digest: duplicates[digest] for digest in repeated} == repeated, duplicates
    return {name: proposal.key for name, proposal in cases.items()}


def _student_portfolio(
    client: httpx.Client, number: str
) -> tuple[dict[str, object], list[PortfolioItem]]:
    offset = 0
    items: list[PortfolioItem] = []
    while True:
        page = PortfolioPage.model_validate(
            call_tool(
                client,
                "get_student_portfolio",
                student_number=number,
                offset=offset,
                limit=2,
            )
        )
        assert page.student["student_number"] == number, page.student
        items.extend(page.items)
        if page.next_offset is None:
            return page.student, items
        assert offset < page.next_offset <= 4, page.next_offset
        offset = page.next_offset


def _assert_portfolios(
    client: httpx.Client,
    fixtures: Fixtures,
    ids: dict[str, str],
    digests: dict[str, str],
) -> dict[str, list[PortfolioItem]]:
    assigned: dict[str, dict[tuple[Kind, str], tuple[ExpectedItem, int | None]]] = (
        defaultdict(dict)
    )
    for item in fixtures.expected:
        for number, order in item.owners:
            assigned[number][item.kind, item.title] = item, order
    snapshots: dict[str, list[PortfolioItem]] = {}
    records: dict[tuple[Kind, str], str] = {}
    for student in fixtures.students:
        profile, items = _student_portfolio(client, student.number)
        assert profile["name"] == student.name, profile
        assert {field: profile[field] for field in PROFILE_FIELDS} == student.profile, (
            profile
        )
        by_title: dict[tuple[Kind, str], PortfolioItem] = {
            (item.kind, item.title): item for item in items
        }
        wanted = assigned[student.number]
        assert len(items) == len(by_title) and by_title.keys() == wanted.keys(), (
            student.number,
            by_title.keys(),
            wanted.keys(),
        )
        for key, item in by_title.items():
            expected, order = wanted[key]
            assert item.author_order == order, (
                student.number,
                key,
                item.author_order,
                order,
            )
            assert all(
                item.fields.get(field) == value
                for field, value in expected.fields.items()
            ), (student.number, key, item.fields, expected.fields)
            actual_sources = {digests[ref.file_id] for ref in item.evidence}
            assert actual_sources == {
                digests[ids[name]] for name in expected.sources
            }, (student.number, key, item.evidence)
            assert (
                item.record_id
                and records.setdefault(key, item.record_id) == item.record_id
            ), (student.number, key)
        snapshots[student.number] = sorted(items, key=lambda item: item.record_id)
    assert len(set(records.values())) == len(fixtures.expected), (
        "A record ID was reused for different works"
    )
    return snapshots


def _assert_ledger(
    factory: sessionmaker[Session],
    job_id: str,
    fixtures: Fixtures,
    digests_by_name: dict[str, str],
    *,
    revoked: bool,
) -> None:
    expected = Counter(
        (number, order, digests_by_name[source])
        for item in fixtures.expected
        for number, order in item.owners
        for source in item.sources
    )
    with factory() as session:
        rows = session.scalars(select(PortfolioContribution)).all()
        assert (
            Counter((row.student_number, row.author_order, row.sha256) for row in rows)
            == expected
        )
        assert len({row.work_id for row in rows}) == len(fixtures.expected)
        assert all(
            row.job_id == job_id and (row.revoked_at is not None) == revoked
            for row in rows
        )
        effects = session.scalars(select(PortfolioProfileEffect)).all()
        assert Counter(row.student_number for row in effects) == Counter(
            s.number for s in fixtures.students
        )
        assert {row.student_number for row in effects if row.created} == {
            s.number for s in fixtures.students if not s.existing
        }
        assert all(
            row.job_id == job_id and (row.reverted_at is not None) == revoked
            for row in effects
        )


def _run(
    factory: sessionmaker[Session],
    directory: Path,
    url: str,
    client: httpx.Client,
    password: str,
    fixtures: Fixtures,
) -> None:
    from app.worker import run_intake

    actor, token = _login(client, "manager", password)
    client.headers["Authorization"] = f"Bearer {token}"
    assert isinstance(actor, str), actor
    baseline = _profiles(factory)
    pi(
        directory,
        url,
        token,
        "为合成学生档案验收创建一个空的收件批次。请调用 prepare_upload，只提交 "
        "idempotency_key=portfolio-acceptance-prepare，报告上传入口后停止。",
        ["prepare_upload"],
    )
    upload = _receipt(factory, actor, "prepare_upload", "portfolio-acceptance-prepare")
    upload_id = str(upload["upload_id"])
    target = str(upload["file_upload_url"])
    assert target == f"{url}/api/v1/intake/{upload_id}/files", target
    ids, digests = _upload_files(target, token, fixtures)
    with factory() as session:
        assert session.get_one(IntakeUpload, upload_id).owner_id == actor
        stored = session.scalars(
            select(IntakeFile).where(IntakeFile.upload_id == upload_id)
        ).all()
        assert {row.id: row.sha256 for row in stored} == digests
    pi(
        directory,
        url,
        token,
        f"收件批次 {upload_id} 已经收到 100 份合成文件。先用 get_upload 核对。"
        f"调用 start_intake，upload_id 为 {upload_id}，purpose 为 portfolio，"
        f"idempotency_key 为 {START_KEY}。省略 file_ids，使用批次里全部文件。排队后停止。",
        ["get_upload", "start_intake"],
    )
    start_args: dict[str, object] = {"upload_id": upload_id, "purpose": "portfolio"}
    started = _receipt(factory, actor, "start_intake", START_KEY, start_args)
    job_id = str(started["job_id"])
    assert started["status"] == "queued" and started["file_count"] == 100, started
    assert run_intake(factory), "Intake worker did not claim the Pi-created job"
    with factory() as session:
        job = session.scalars(select(IntakeJob)).one()
        assert job.id == job_id and job.owner_id == actor and job.upload_id == upload_id
        assert job.processed_files == 100 and set(job.file_ids) == set(digests), (
            job.status
        )
    assert (
        call_tool(client, "start_intake", **start_args, idempotency_key=START_KEY)
        == started
    )
    assert _profiles(factory) == baseline, "Preview changed the student database"
    initial = call_tool(client, "preview_import", job_id=job_id, summary_only=True)
    assert initial["status"] == "needs_input" and not initial.get("items"), initial
    assert initial["counts"] == {
        "create": 96,
        "update": 24,
        "duplicate": 5,
        "review": 4,
    }, initial
    keys = _preview_checks(factory, client, job_id, fixtures, ids, digests)
    conflicts = MAPPINGS.validate_python(initial["conflicts"])
    assert {row["key"] for row in conflicts} == set(keys.values()), conflicts

    first, second, third, fourth = fixtures.students[:4]
    resolve_key = "portfolio-acceptance-resolve"
    pi(
        directory,
        url,
        token,
        f"继续登记 job_id={job_id}。先调用 preview_import，必须传 summary_only=true，查看待确认项和 version。"
        f"我已核实：重名实例合成实践只登记给学号 {first.number}；"
        f"《合成协作学习证据研究》的论文和录用通知各关联 {third.number}（第一作者）和 {second.number}（第二作者）；"
        f"学号 {fourth.number} 的专业冲突行以档案为准，请跳过冲突行。"
        f"用 resolve_conflicts 一次性处理以上四项，expected_version 用刚查到的 version，"
        f"idempotency_key={resolve_key}。补正后停止。",
        ["preview_import", "resolve_conflicts"],
    )
    resolved = _receipt(factory, actor, "resolve_conflicts", resolve_key)
    assert resolved["status"] == "done" and not resolved.get("conflicts"), resolved
    assert resolved["counts"] == {
        "create": 98,
        "update": 25,
        "duplicate": 5,
        "skip": 1,
    }, resolved
    with factory() as session:
        for source in (fixtures.ambiguous, *fixtures.coauthored):
            expected = (
                {first.number: None}
                if source == fixtures.ambiguous
                else {third.number: 1, second.number: 2}
            )
            item = Proposal.model_validate(
                session.get_one(IntakeItem, (job_id, keys[source.name])).data
            )
            assert {
                student.student_number: student.author_order
                for student in item.students
            } == expected, item
        skipped = session.get_one(IntakeItem, (job_id, keys[fixtures.conflict.name]))
        assert Proposal.model_validate(skipped.data).action == "skip", skipped.data
    assert _profiles(factory) == baseline, (
        "Resolving preview conflicts wrote student records"
    )

    pi(
        directory,
        url,
        token,
        f"继续 job_id={job_id}。用 preview_import(summary_only=true) 检查当前版本与冲突。"
        f"若无待确认项，调用 apply_import，使用当前 version 作为 expected_version，"
        f"idempotency_key={APPLY_KEY}。返回结果后停止。",
        ["preview_import", "apply_import"],
    )
    apply_args = {"job_id": job_id, "expected_version": resolved["version"]}
    applied = _receipt(factory, actor, "apply_import", APPLY_KEY, apply_args)
    assert applied["status"] == "applied", applied
    assert _profiles(factory) == {
        s.number: {"name": s.name, **s.profile} for s in fixtures.students
    }
    snapshot = _assert_portfolios(client, fixtures, ids, digests)
    assert (
        call_tool(client, "apply_import", **apply_args, idempotency_key=APPLY_KEY)
        == applied
    )
    assert _assert_portfolios(client, fixtures, ids, digests) == snapshot, (
        "Apply replay changed portfolio records"
    )
    assert call_tool(client, "get_job", job_id=job_id)["version"] == applied["version"]
    digests_by_name = {name: digests[file_id] for name, file_id in ids.items()}
    _assert_ledger(factory, job_id, fixtures, digests_by_name, revoked=False)
    print(
        json.dumps(
            {
                "job_id": job_id,
                "verified_students": len(snapshot),
                "verified_links": sum(map(len, snapshot.values())),
                "apply_replay": "ok",
            }
        ),
        flush=True,
    )

    _rollback(
        factory,
        directory,
        url,
        client,
        actor,
        token,
        job_id,
        applied["version"],
        baseline,
        fixtures,
    )
    _assert_ledger(factory, job_id, fixtures, digests_by_name, revoked=True)


def _rollback(
    factory: sessionmaker[Session],
    directory: Path,
    url: str,
    client: httpx.Client,
    actor: str,
    token: str,
    job_id: str,
    version: object,
    baseline: dict[str, dict[str, str | None]],
    fixtures: Fixtures,
) -> None:
    preserved = fixtures.students[-1]
    profile, _ = _student_portfolio(client, preserved.number)
    manual = "人工补录的独立研究方向"
    call_tool(
        client,
        "update_student_profile",
        student_number=preserved.number,
        direction=manual,
        expected_version=profile["version"],
        idempotency_key="benchmark-manual-edit",
    )
    pi(
        directory,
        url,
        token,
        f"请先用 get_import_history 找到已应用的合成批次 {job_id}。撤销该批，"
        f"用 rollback_import，expected_version 使用历史中的当前版本，idempotency_key={ROLLBACK_KEY}。",
        ["get_import_history", "rollback_import"],
    )
    rollback_args = {"job_id": job_id, "expected_version": version}
    rolled_back = _receipt(
        factory, actor, "rollback_import", ROLLBACK_KEY, rollback_args
    )
    assert rolled_back["status"] == "rolled_back", rolled_back
    assert (
        call_tool(
            client, "rollback_import", **rollback_args, idempotency_key=ROLLBACK_KEY
        )
        == rolled_back
    )
    after = _profiles(factory)
    manual_profile = after.pop(preserved.number)
    assert (
        manual_profile["name"] == preserved.name
        and manual_profile["direction"] == manual
    ), manual_profile
    assert after == baseline, (after, baseline)
    for number in (*baseline, preserved.number):
        profile, items = _student_portfolio(client, number)
        assert not items, (number, items)
        if number == preserved.number:
            assert profile["direction"] == manual, profile
    for student in fixtures.students:
        if student.existing or student == preserved:
            continue
        result = tool_result(
            client, "get_student_portfolio", student_number=student.number
        )
        assert (
            result["isError"]
            and RESPONSE.validate_python(result["structuredContent"])["status"] == 404
        ), (student.number, result)
    history = call_tool(client, "get_import_history", offset=0, limit=5)
    assert [
        (item["job_id"], item["status"])
        for item in MAPPINGS.validate_python(history["items"])
    ] == [(job_id, "rolled_back")], history
    with factory() as session:
        job = session.scalars(select(IntakeJob)).one()
        assert job.status == "rolled_back" and job.version == rolled_back["version"], (
            job.status
        )
    print(
        json.dumps(
            {
                "job_id": job_id,
                "status": "rolled_back",
                "preserved_manual_edit": preserved.number,
                "rollback_replay": "ok",
            }
        ),
        flush=True,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--fixtures-only", action="store_true")
    options = parser.parse_args()
    seed_value = int(options.seed)
    fixtures = _fixture(seed_value)
    _check_fixtures(fixtures)
    assert fixtures == _fixture(seed_value), (
        "Fixture bytes or order are nondeterministic"
    )
    if options.fixtures_only:
        return
    if "deepseek" not in MODEL.lower():
        parser.error("PI_MODEL must name a configured DeepSeek model")
    with TemporaryDirectory(prefix="innograd-portfolio-pi-") as tmp:
        root = Path(tmp)
        directory = root / "agent"
        directory.mkdir(mode=0o700)
        models = Path.home() / ".pi/agent/models.json"
        if models.is_file():
            (directory / "models.json").symlink_to(models)
        os.environ.update(
            DATABASE_URL=f"sqlite:///{root / 'portfolio.db'}",
            FILE_ROOT=str(root / "files"),
            AI_MODE="rules",
            MINERU_BASE_URL="",
            MCP_ONLY="1",
            PYTHON_DOTENV_DISABLED="1",
        )
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND,
            check=True,
        )
        engine, factory = connect()
        try:
            passwords = seed(factory)
            _seed_students(factory, root, fixtures)
            with (
                server() as url,
                httpx.Client(base_url=url, trust_env=False, timeout=20) as client,
            ):
                _run(factory, directory, url, client, passwords["manager"], fixtures)
        finally:
            engine.dispose()


if __name__ == "__main__":
    main()
