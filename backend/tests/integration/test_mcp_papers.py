"""R5/R6 through the intake boundary and the ordinary submission command."""

import hashlib
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from httpx import Client
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import (
    Archive,
    AttachmentAnalysis,
    Decision,
    File,
    Submission,
    Supervision,
    User,
    Version,
)
from app.intake.contracts import Material, Outcome, Processor, Resolver
from app.intake.paper_store import STRING_LIST, draft_of, json_field, object_dict
from app.intake.papers import TOOLS, process, resolve
from app.materials.parsing import attachment_text
from app.mcp.contracts import Context
from app.seed_scenarios import docx_bytes
from app.submissions.commands import open_progress_update

AppEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]
_FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "paper-external-article"
_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_PDFS = ("article-page", "author-order", "acceptance", "contribution")
_PROCESS: Processor = process
_RESOLVE: Resolver = resolve


@pytest.fixture
def ctx(app_env: AppEnv) -> Iterator[Context]:
    app, _, ids = app_env
    factory: sessionmaker[Session] = app.state.sessions
    with factory() as session:
        yield Context(
            session,
            session.get_one(User, ids["student1"]),
            app.state.file_root,
            "http://testserver",
        )


def _upload(ctx: Context, name: str, data: bytes) -> Material:
    identifier = str(uuid4())
    key = str(uuid4())
    file_hash = hashlib.sha256(data).hexdigest()
    media = "application/pdf" if name.endswith(".pdf") else _DOCX
    ctx.root.mkdir(exist_ok=True)
    _ = (ctx.root / key).write_bytes(data)
    blocks = attachment_text(
        {
            "id": identifier,
            "sha256": file_hash,
            "storage_key": key,
            "media_type": media,
        },
        ctx.root,
    )
    return Material(identifier, name, media, key, file_hash, len(data), blocks)


def _proofs(ctx: Context, *kinds: str) -> list[Material]:
    paths = [_FIXTURES / f"proof-{kind}.pdf" for kind in kinds]
    return [_upload(ctx, path.name, path.read_bytes()) for path in paths]


def _doc(ctx: Context, title: str, **fields: str) -> Material:
    return _upload(ctx, "论文.docx", docx_bytes(title, fields))


def _one(ctx: Context, *materials: Material) -> Outcome:
    (result,) = _PROCESS(ctx, list(materials), False)
    return result


def _form(result: Outcome) -> dict[str, object]:
    return object_dict(result.data["form"])


def _sub(ctx: Context, item: Outcome) -> Submission:
    return ctx.session.get_one(Submission, str(item.data["submission_id"]))


def test_acceptance_proofs_resume_and_submit(ctx: Context, app_env: AppEnv) -> None:
    _, clients, ids = app_env
    originals = _proofs(ctx, *_PDFS[:3])
    (preview,) = _PROCESS(ctx, originals, True)
    assert preview.data["missing"] == ["contribution"]
    assert ctx.session.scalar(select(Submission)) is None
    assert ctx.session.scalar(select(File)) is None
    item = _one(ctx, *reversed(originals))
    assert item.status == "needs_input" and "贡献" in item.summary
    assert item.data["missing"] == ["contribution"]
    assert item.data["reviewer_id"] == ids["teacher"]
    assert _form(item)["publication_status"] == "accepted"
    assert _form(item)["author_order"] == 1
    assert _form(item)["author_identity"] == "first_author"
    assert _form(item)["journal"] == "合成学术交流期刊"
    assert "publication_date" not in _form(item)
    assert (
        _form(item)["article_url"] == "https://example.org/innograd/synthetic-2026-001"
    )
    assert _form(item)["doi"] == "10.1234/innograd.synthetic.2026.001"
    ctx.session.commit()
    ready = _RESOLVE(ctx, item, {"contribution": "我负责设计实验和整理数据。"})
    assert ready.status == "done"
    assert ready.data["submission_id"] == item.data["submission_id"]
    assert ready.data["missing"] == []
    assert "student" in json.dumps(ready.data["evidence"])
    sub = _sub(ctx, ready)
    file_ids = STRING_LIST.validate_python(ready.data["file_ids"])
    assert len(file_ids) == 3
    ctx.session.commit()
    for file_id in file_ids:
        row = ctx.session.get_one(File, file_id)
        assert row.submission_id == sub.id and row.owner_id == ctx.user.id
        assert ctx.session.get_one(AttachmentAnalysis, file_id).status == "ready"
        url = f"/api/v1/files/{file_id}/download"
        assert (
            clients["student1"].get(url).content == (_FIXTURES / row.name).read_bytes()
        )
        assert clients["student2"].get(url).status_code == 404
    response = clients["student1"].post(
        f"/api/v1/submissions/{sub.id}/submit",
        headers={"Idempotency-Key": str(uuid4())},
        json={"expected_lock_version": ready.data["lock_version"]},
    )
    assert response.status_code == 202, response.text
    version = ctx.session.get_one(Version, response.json()["version_id"])
    snapshot = json_field(version, "snapshot")
    assert snapshot["file_ids"] == file_ids
    assert object_dict(snapshot["form"])["publication_status"] == "accepted"
    assert set(object_dict(snapshot["file_roles"]).values()) == {
        "acceptance_proof",
        "article_page",
        "author_order_proof",
    }


def test_duplicate_upload_and_later_proof(ctx: Context) -> None:
    acceptance = _one(ctx, *_proofs(ctx, "acceptance"))
    article = _one(ctx, *_proofs(ctx, "article-page"))
    assert article.data["submission_id"] == acceptance.data["submission_id"]
    assert _form(article)["article_url"] and article.data["missing"] == ["contribution"]
    complete = _one(ctx, *_proofs(ctx, *_PDFS))
    assert complete.status == "done", complete.data
    assert _form(complete)["contribution"] == "负责实验设计、数据分析和论文初稿撰写。"
    repeated = _one(ctx, *_proofs(ctx, *reversed(_PDFS)))
    assert repeated.status == "skipped"
    assert repeated.data["lock_version"] == complete.data["lock_version"]
    assert repeated.data["file_ids"] == complete.data["file_ids"]
    assert len(ctx.session.scalars(select(Submission)).all()) == 1
    assert len(ctx.session.scalars(select(File)).all()) == 4


def test_concurrent_jobs_create_one_draft(ctx: Context, app_env: AppEnv) -> None:
    app, _, ids = app_env
    factory: sessionmaker[Session] = app.state.sessions
    files = _proofs(ctx, "acceptance", "acceptance")
    ready = Barrier(2)

    def ingest(material: Material) -> Outcome:
        with factory.begin() as session:
            student = session.get_one(User, ids["student1"])
            ready.wait(timeout=5)
            return _one(replace(ctx, session=session, user=student), material)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(ingest, files)
    assert first.data["submission_id"] == second.data["submission_id"]
    assert first.data["file_ids"] == second.data["file_ids"]
    assert len(ctx.session.scalars(select(Submission)).all()) == 1
    assert len(ctx.session.scalars(select(File)).all()) == 1


def test_legacy_aliases_join_and_conflicting_doi_waits(
    ctx: Context, app_env: AppEnv
) -> None:
    _, _, ids = app_env
    row = Submission(
        student_id=ctx.user.id,
        reviewer_id=ids["teacher"],
        kind="paper",
        draft={"form": {"title": "旧稿", "doi": "https://doi.org/10.1200/AbC"}},
    )
    ctx.session.add(row)
    ctx.session.flush()
    supplement = _one(
        ctx,
        _doc(ctx, "题名：旧稿", 录用日期="2025-05-01"),
        _doc(ctx, "DOI: 10.1200/abc", 文章链接="https://example.org/work"),
    )
    assert supplement.data["submission_id"] == row.id
    assert _form(supplement)["publication_status"] == "accepted"
    assert _form(supplement)["article_url"] == "https://example.org/work"
    conflict = _one(ctx, _doc(ctx, "题名：旧稿", DOI="10.1200/different"))
    assert conflict.status == "needs_input"
    assert len(ctx.session.scalars(select(Submission)).all()) == 1
    assert len(ctx.session.scalars(select(File)).all()) == 2


def test_references_never_support_publication_or_identity(ctx: Context) -> None:
    material = _doc(
        ctx,
        "题目：在投稿",
        投稿日期="2025-05-01",
        参考文献="References",
        DOI="10.1000/other",
        发表日期="2025-05-02",
    )
    item = _one(ctx, material)
    assert _form(item)["publication_status"] == "submitted"
    assert "doi" not in _form(item) and "publication_date" not in _form(item)
    with pytest.raises(HTTPException) as error:
        TOOLS[0].execute(
            ctx,
            {
                "submission_id": item.data["submission_id"],
                "expected_lock_version": item.data["lock_version"],
                "changes": [
                    {
                        "file_id": material.file_id,
                        "paragraph_id": "p-5",
                        "field": "doi",
                        "value": "10.1000/other",
                        "quote": "DOI：10.1000/other",
                    }
                ],
            },
        )
    assert error.value.status_code == 422


def test_standalone_doi_link_can_be_attached_to_unidentified_draft(
    ctx: Context,
) -> None:
    draft = _one(ctx, _doc(ctx, "题名：暂未编配 DOI 的论文", 作者="演示学生一"))
    link = _one(ctx, _doc(ctx, "https://doi.org/10.1234/NEW"))
    assert link.status == "needs_input" and link.data["submission_id"] is None
    assert len(ctx.session.scalars(select(Submission)).all()) == 1
    linked = _RESOLVE(ctx, link, {"submission_id": draft.data["submission_id"]})
    assert linked.data["submission_id"] == draft.data["submission_id"]
    assert _form(linked)["doi"] == "10.1234/new"
    assert _form(linked)["article_url"] == "https://doi.org/10.1234/NEW"
    assert "publication_status" not in _form(linked)


def test_missing_doi_then_url_and_coauthors(ctx: Context, app_env: AppEnv) -> None:
    _, _, ids = app_env
    first = _one(
        ctx,
        _doc(
            ctx, "标题：共同研究", 作者="演示学生二、演示学生一", 录用日期="2025-09-10"
        ),
    )
    assert "doi_or_article_url" in str(first.data["missing"])
    assert _form(first)["author_order"] == 2
    url = _one(ctx, _doc(ctx, "标题：共同研究", 文章链接="https://example.org/shared"))
    assert url.data["submission_id"] == first.data["submission_id"]
    added = _one(ctx, _doc(ctx, "标题：共同研究", DOI="https://doi.org/10.1000/SHARED"))
    assert _form(added)["doi"] == "10.1000/shared"
    assert _form(added)["publication_status"] == "accepted"
    assert added.data["submission_id"] == first.data["submission_id"]
    coauthor = replace(ctx, user=ctx.session.get_one(User, ids["student2"]))
    other = _one(
        coauthor,
        _doc(
            ctx, "标题：共同研究", 作者="演示学生二、演示学生一", DOI="10.1000/shared"
        ),
    )
    assert other.data["submission_id"] != first.data["submission_id"]
    assert _form(other)["author_order"] == 1 and "publication_status" not in _form(
        other
    )
    with pytest.raises(HTTPException) as denied:
        _RESOLVE(coauthor, added, {"contribution": "他人材料"})
    assert denied.value.status_code == 404


def test_ambiguous_authors_and_distinct_papers(ctx: Context) -> None:
    ambiguous = _doc(
        ctx, "题目：同名作者", 作者="演示学生一、演示学生一", DOI="10.1234/ambiguity"
    )
    other = _doc(ctx, "题目：另一篇", 作者="演示学生一", 预计发表日期="2025-01-01")
    items = _PROCESS(ctx, [other, ambiguous], False)
    assert len(items) == 2
    assert all("publication_status" not in _form(item) for item in items)
    first = next(item for item in items if _form(item)["title"] == "同名作者")
    assert "author_order" not in _form(first)
    fixed = _RESOLVE(ctx, first, {"author_order": 2})
    assert _form(fixed)["author_order"] == 2
    assert _form(fixed)["author_identity"] == "other_author"
    with pytest.raises(HTTPException) as rejected:
        _RESOLVE(ctx, fixed, {"publication_status": "published"})
    assert rejected.value.status_code == 422


def test_hand_edits_clears_and_stale_answers_are_protected(ctx: Context) -> None:
    item = _one(ctx, *_proofs(ctx, "acceptance", "article-page"))
    sub = _sub(ctx, item)
    draft = draft_of(sub)
    form = _form(item).copy()
    form.update(contribution="手写的贡献", journal="")
    sub.draft = {**draft, "form": form}
    sub.lock_version += 1
    ctx.session.flush()
    with pytest.raises(HTTPException) as stale:
        _RESOLVE(ctx, item, {"contribution": "旧客户端回复"})
    assert stale.value.status_code == 409
    updated = _one(
        ctx,
        *_proofs(ctx, "contribution"),
        _doc(ctx, "题目：" + str(form["title"]), 期刊="新刊名"),
    )
    assert updated.status == "needs_input"
    assert _form(updated)["contribution"] == "手写的贡献"
    assert _form(updated)["journal"] == ""
    assert set(object_dict(updated.data["conflicts"])) == {"contribution", "journal"}


def test_proposal_requires_current_owned_exact_evidence(
    ctx: Context, app_env: AppEnv
) -> None:
    _, _, ids = app_env
    source = _doc(ctx, "跨学科通讯", 题目="外部提议", DOI="10.1111/demo")
    item = _one(ctx, source)
    assert "journal" not in _form(item)
    (tool,) = TOOLS
    assert tool.name == "propose_changes" and tool.write
    change: dict[str, object] = {
        "file_id": source.file_id,
        "field": "journal",
        "value": "跨学科通讯",
        "paragraph_id": "p-1",
        "quote": "跨学科通讯",
    }
    args: dict[str, object] = {
        "submission_id": item.data["submission_id"],
        "expected_lock_version": item.data["lock_version"],
        "changes": [change],
    }
    for bad in (
        {"quote": "虚构的引文"},
        {"value": "虚构期刊"},
        {"paragraph_id": "p-2"},
        {"field": "publication_status", "value": "published"},
        {"file_id": str(uuid4())},
    ):
        with pytest.raises(HTTPException) as error:
            tool.execute(ctx, {**args, "changes": [change, {**change, **bad}]})
        assert error.value.status_code in (404, 422)
        assert "journal" not in object_dict(draft_of(_sub(ctx, item))["form"])
    with pytest.raises(HTTPException) as denied:
        tool.execute(
            replace(ctx, user=ctx.session.get_one(User, ids["student2"])), args
        )
    assert denied.value.status_code == 404
    result = object_dict(tool.execute(ctx, args))
    data = object_dict(result["data"])
    assert object_dict(data["form"])["journal"] == "跨学科通讯"
    assert "external_agent" in json.dumps(data["evidence"])
    with pytest.raises(HTTPException) as stale:
        tool.execute(ctx, args)
    assert stale.value.status_code == 409


def test_wait_for_reviewer_and_identification(ctx: Context, app_env: AppEnv) -> None:
    _, _, ids = app_env
    teacher = User(
        name="另一位导师", username="additional", password_hash="unused", role="teacher"
    )
    ctx.session.add(teacher)
    ctx.session.flush()
    ctx.session.add(
        Supervision(
            student_id=ctx.user.id, teacher_id=teacher.id, valid_from="2025-01-01"
        )
    )
    unknown = _one(ctx, _doc(ctx, "未标注的资料"))
    assert unknown.status == "needs_input" and unknown.data["submission_id"] is None
    identified = _RESOLVE(ctx, unknown, {"title": "待确认论文"})
    assert identified.data["missing"] == ["reviewer_id"]
    assert ctx.session.scalar(select(Submission)) is None
    with pytest.raises(HTTPException):
        _RESOLVE(ctx, identified, {"reviewer_id": ids["manager"]})
    chosen = _RESOLVE(ctx, identified, {"reviewer_id": teacher.id})
    assert _sub(ctx, chosen).reviewer_id == teacher.id
    assert _form(chosen)["title"] == "待确认论文"
    assert len(STRING_LIST.validate_python(chosen.data["file_ids"])) == 1


def test_frozen_version_waits_for_progress_update(ctx: Context) -> None:
    complete = _one(ctx, *_proofs(ctx, *_PDFS))
    sub = _sub(ctx, complete)
    version = Version(submission_id=sub.id, number=1, snapshot=draft_of(sub))
    ctx.session.add(version)
    ctx.session.flush()
    sub.current_version_id = version.id
    sub.status = "pending_review"
    page = _doc(
        ctx,
        "题目：" + str(_form(complete)["title"]),
        发表日期="2026-12-10",
        DOI=str(_form(complete)["doi"]),
    )
    waiting = _one(ctx, page)
    assert waiting.data["missing"] == ["review_decision"]
    decision = Decision(
        version_id=version.id,
        reviewer_id=sub.reviewer_id,
        outcome="approved",
        opinion="通过",
    )
    ctx.session.add(decision)
    ctx.session.flush()
    archive = Archive(version_id=version.id, decision_id=decision.id)
    ctx.session.add(archive)
    ctx.session.flush()
    sub.status = "archived"
    sub.effective_archive_id = archive.id
    pending = _one(ctx, page)
    assert pending.data["next_action"] == "open_progress_update"
    assert _form(pending)["publication_status"] == "accepted"
    assert (
        sub.status == "archived"
        and ctx.session.scalar(select(File).where(File.sha256 == page.sha256)) is None
    )
    open_progress_update(ctx.session, ctx.user, sub.id, sub.lock_version, "正式刊载")
    updated = _RESOLVE(ctx, pending, {"submission_id": sub.id})
    assert updated.data["submission_id"] == sub.id
    assert _form(updated)["publication_status"] == "published"
    assert (
        object_dict(json_field(version, "snapshot")["form"])["publication_status"]
        == "accepted"
    )
    assert sub.effective_archive_id == archive.id
