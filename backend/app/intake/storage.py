"""Authenticated transfer and immutable original storage."""

import hashlib
import hmac
import os
import secrets
import stat
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, BinaryIO
from urllib.parse import quote
from uuid import UUID, uuid4
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..access import authenticated, get_session
from ..db import Audit, Submission, User, Version
from ..db import File as SubmissionFile
from ..mcp import auth
from ..mcp.contracts import Arguments, Context
from .batches import (
    MAX_FILE_SIZE,
    MAX_FILES,
    MAX_PORTFOLIO_FILES,
    MAX_UPLOAD_SIZE,
    IntakeDownload,
    IntakeFile,
    IntakeUpload,
    authorized,
    covers_scope,
    current_scope,
    instant,
)

router = APIRouter()
CHUNK_SIZE = 1024 * 1024
DOWNLOAD_TTL = timedelta(minutes=10)
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV = "text/csv"

_MEDIA = {
    ".pdf": PDF,
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".docx": DOCX,
    ".xlsx": XLSX,
    ".csv": CSV,
}
_MAGIC = {
    PDF: b"%PDF-",
    "image/png": b"\x89PNG\r\n\x1a\n",
    "image/jpeg": b"\xff\xd8\xff",
}


def upload_for(session: Session, user: User, upload_id: str) -> IntakeUpload:
    upload = session.get(IntakeUpload, upload_id, populate_existing=True)
    if (
        upload is None
        or not authorized(user, upload.owner_id, upload.owner_role)
        or not covers_scope(
            session, user.id, current_scope(session, user), upload.scope_ids
        )
    ):
        raise HTTPException(404, "收件不存在或无权访问")
    return upload


class _Snapshot(BaseModel):
    file_ids: list[str] = Field(default_factory=list)


class _VisibleVersion(BaseModel):
    snapshot: _Snapshot


class ExpectedFile(Arguments):
    name: str = Field(min_length=1, max_length=255)
    size: int | None = Field(default=None, gt=0, le=MAX_FILE_SIZE)
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    media_type: str | None = Field(default=None, min_length=1, max_length=100)


def file_for(session: Session, user: User, file_id: str) -> IntakeFile | SubmissionFile:
    row = session.get(IntakeFile, file_id)
    if row is not None:
        upload = session.get(IntakeUpload, row.upload_id)
        if upload is None or upload.owner_id == user.id:
            upload_for(session, user, row.upload_id)
            return row
        # Only an individual student's original can be shared via a frozen submission.
        if upload.owner_role != "student" or row.media_type in (CSV, XLSX):
            raise HTTPException(404, "文件不存在或无权访问")
        prior = session.scalar(
            select(SubmissionFile).where(
                SubmissionFile.owner_id == upload.owner_id,
                SubmissionFile.storage_key == row.storage_key,
                SubmissionFile.sha256 == row.sha256,
                SubmissionFile.size == row.size,
                SubmissionFile.media_type == row.media_type,
            )
        )
    else:
        prior = session.get(SubmissionFile, file_id)
    submission = session.get(Submission, prior.submission_id) if prior else None
    if prior is not None and submission is not None and user.enabled:
        if row is not None and prior.owner_id != submission.student_id:
            raise HTTPException(404, "文件不存在或无权访问")
        if submission.student_id == user.id and user.role == "student":
            return prior
        if submission.current_version_id and submission.student_id in current_scope(
            session, user
        ):
            versions = session.scalars(
                select(Version).where(Version.submission_id == submission.id)
            )
            for version in versions:
                try:
                    snapshot = _VisibleVersion.model_validate(
                        version, from_attributes=True
                    ).snapshot
                except ValidationError:
                    continue
                if prior.id in snapshot.file_ids:
                    return row or prior
    raise HTTPException(404, "文件不存在或无权访问")


def file_metadata(row: IntakeFile | SubmissionFile) -> dict[str, object]:
    return {
        "file_id": row.id,
        "name": row.name,
        "media_type": row.media_type,
        "sha256": row.sha256,
        "size": row.size,
        "status": "ready" if isinstance(row, IntakeFile) else row.status,
    }


def transfer_url(ctx: Context, path: str) -> str:
    return ctx.base_url.rstrip("/") + path


def issue_download(ctx: Context, file_id: str) -> dict[str, object]:
    row = file_for(ctx.session, ctx.user, file_id)
    ctx.session.execute(
        delete(IntakeDownload).where(IntakeDownload.expires_at <= instant())
    )
    token = secrets.token_urlsafe(32)
    expires_at = (datetime.now(UTC) + DOWNLOAD_TTL).isoformat(timespec="microseconds")
    ctx.session.add(
        IntakeDownload(
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            owner_id=ctx.user.id,
            owner_role=ctx.user.role,
            file_id=row.id,
            expires_at=expires_at,
        )
    )
    return {
        "file_id": row.id,
        "download_url": transfer_url(ctx, f"/api/v1/intake/downloads/{token}"),
        "expires_at": expires_at,
    }


def original_path(root: Path, storage_key: str) -> Path:
    try:
        if str(UUID(storage_key)) == storage_key:
            return root / storage_key
    except ValueError:
        pass
    raise ValueError("无效的原件存储引用")


def open_verified(root: Path, storage_key: str, size: int, sha256: str) -> BinaryIO:
    path = original_path(root, storage_key)
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(descriptor, "rb")
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or size < 1 or metadata.st_size != size:
            raise ValueError("原件大小校验失败")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if not hmac.compare_digest(digest, sha256):
            raise ValueError("原件摘要校验失败")
        stream.seek(0)
        return stream
    except BaseException:
        stream.close()
        raise


def csv_text(raw: bytes) -> str:
    if raw.startswith(tuple(_MAGIC.values()) + (b"PK\x03\x04",)):
        raise ValueError("文件内容不是 CSV 文本")
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            value = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if value.strip() and not any(
            ord(char) < 32 and char not in "\t\r\n" for char in value
        ):
            return value
    raise ValueError("CSV 必须是 UTF-8 或 GB18030 文本")


def _verify_office(path: Path, media_type: str) -> None:
    main = "word/document.xml" if media_type == DOCX else "xl/workbook.xml"
    with ZipFile(path) as archive:
        entries = archive.infolist()
        names = archive.namelist()
        if (
            len(entries) > 2000
            or len(names) != len(set(names))
            or sum(entry.file_size for entry in entries) > 64 * 1024 * 1024
            or any(
                entry.file_size > 16 * 1024 * 1024
                or entry.flag_bits & 1
                or entry.filename.endswith("vbaProject.bin")
                for entry in entries
            )
            or main not in names
            or "[Content_Types].xml" not in names
        ):
            raise ValueError("Office 文件不受支持或超过展开限制")
        for name in names:
            if not name.endswith((".xml", ".rels")):
                continue
            xml = archive.read(name).replace(b"\0", b"").upper()
            if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                raise ValueError("Office 文件包含不受支持的 XML 声明")


def _verified_media(path: Path, name: str, declared: str | None) -> str:
    actual = _MEDIA.get(Path(name).suffix.lower())
    submitted = declared.partition(";")[0].strip().lower() if declared else ""
    allowed = {"", "application/octet-stream", actual}
    if actual == CSV:
        allowed.update(("application/csv", "text/plain", "application/vnd.ms-excel"))
    if actual is None or submitted not in allowed:
        raise ValueError("文件声明的类型与支持的文件格式不符")
    if actual in (DOCX, XLSX):
        _verify_office(path, actual)
    elif actual == CSV:
        csv_text(path.read_bytes())
    else:
        with path.open("rb") as stream:
            if not stream.read(8).startswith(_MAGIC[actual]):
                raise ValueError("文件内容与声明的类型不符")
    return actual


def _name(filename: str | None) -> str:
    name = "".join(
        char
        for char in (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
        if char.isprintable()
    ).strip()
    if not 1 <= len(name) <= 255:
        raise HTTPException(422, "文件名长度必须在 1 至 255 个字符之间")
    return name


@dataclass(frozen=True)
class _Staged:
    path: Path
    size: int
    sha256: str
    media_type: str


def _stage(
    root: Path,
    incoming: UploadFile,
    name: str,
    expected_size: int | None,
    expected_sha: str | None,
) -> _Staged:
    size = 0
    digest = hashlib.sha256()
    with NamedTemporaryFile(dir=root, prefix=".intake-", delete=False) as stream:
        path = Path(stream.name)
        try:
            if incoming.size is not None and incoming.size > MAX_FILE_SIZE:
                raise HTTPException(413, "文件超过 50 MiB")
            while chunk := incoming.file.read(CHUNK_SIZE):
                size += len(chunk)
                if size > MAX_FILE_SIZE:
                    raise HTTPException(413, "文件超过 50 MiB")
                digest.update(chunk)
                stream.write(chunk)
            if not size or (expected_size is not None and size != expected_size):
                raise HTTPException(422, "文件为空或与声明的大小不符")
            sha256 = digest.hexdigest()
            if expected_sha is not None and not hmac.compare_digest(
                sha256, expected_sha.lower()
            ):
                raise HTTPException(422, "文件内容与声明的 SHA-256 不符")
            stream.flush()
            media_type = _verified_media(path, name, incoming.content_type)
            os.fchmod(stream.fileno(), 0o400)
            os.fsync(stream.fileno())
        except (BadZipFile, ValueError, RuntimeError, zlib.error, EOFError) as exc:
            path.unlink(missing_ok=True)
            raise HTTPException(422, "文件无效或与声明的类型不符") from exc
        except BaseException:
            path.unlink(missing_ok=True)
            raise
    return _Staged(path, size, sha256, media_type)


def _match_manifest(upload: IntakeUpload, name: str, staged: _Staged) -> None:
    if not upload.manifest:
        return
    for item in upload.manifest:
        expected = ExpectedFile.model_validate(item)
        if (
            expected.name == name
            and expected.size in (None, staged.size)
            and (expected.sha256 is None or expected.sha256.lower() == staged.sha256)
            and expected.media_type in (None, staged.media_type)
        ):
            return
    raise HTTPException(422, "文件与收件清单不符，请核对名称、大小、类型和 SHA-256")


@dataclass(frozen=True)
class _Uploader:
    user_id: str
    role: str
    client_id: str | None


def _uploader(request: Request, session: Session) -> tuple[_Uploader, User]:
    headers = request.headers.getlist("authorization")
    if not headers:
        user = authenticated(request, session)
        return _Uploader(user.id, user.role, None), user
    scheme, _, token = headers[0].partition(" ")
    if len(headers) != 1 or scheme.lower() != "bearer":
        raise HTTPException(401, "请使用有效的 MCP Bearer 令牌")
    principal = auth.authenticate(session, token, str(request.base_url))
    if "write" not in principal.scopes:
        raise HTTPException(403, "上传材料需要 MCP write 权限")
    user = principal.user
    return _Uploader(user.id, user.role, principal.client_id), user


def _preflight(
    upload_id: str,
    request: Request,
    session: Annotated[Session, Depends(get_session)],
) -> _Uploader:
    identity, user = _uploader(request, session)
    upload_for(session, user, upload_id)
    session.rollback()
    return identity


def _persist_upload(
    session: Session,
    request: Request,
    identity: _Uploader,
    upload_id: str,
    root: Path,
    name: str,
    staged: _Staged,
) -> dict[str, object]:
    # External OAuth verification must complete before taking the upload lock.
    current, user = _uploader(request, session)
    if current != identity:
        raise HTTPException(403, "上传期间身份已变更")
    user_id = identity.user_id
    locked = session.scalar(
        update(IntakeUpload)
        .where(IntakeUpload.id == upload_id, IntakeUpload.owner_id == user_id)
        .values(updated_at=instant())
        .returning(IntakeUpload.id)
    )
    if locked is None:
        raise HTTPException(404, "收件不存在或无权访问")
    upload = upload_for(session, user, upload_id)
    _match_manifest(upload, name, staged)
    prior = session.scalar(
        select(IntakeFile).where(
            IntakeFile.upload_id == upload_id,
            IntakeFile.name == name,
            IntakeFile.sha256 == staged.sha256,
        )
    )
    if prior is not None:
        result = file_metadata(prior)
        session.commit()
        return result
    count, total = session.execute(
        select(
            func.count(IntakeFile.id), func.coalesce(func.sum(IntakeFile.size), 0)
        ).where(IntakeFile.upload_id == upload_id)
    ).one()
    limit = MAX_FILES if user.role == "student" else MAX_PORTFOLIO_FILES
    if count >= limit or total + staged.size > MAX_UPLOAD_SIZE:
        raise HTTPException(413, f"本次收件最多 {limit} 份、合计 200 MiB")
    file_id = str(uuid4())
    row = IntakeFile(
        id=file_id,
        upload_id=upload_id,
        name=name,
        size=staged.size,
        media_type=staged.media_type,
        sha256=staged.sha256,
        storage_key=str(uuid4()),
    )
    upload.scope_ids = sorted(current_scope(session, user))
    session.add_all(
        [row, Audit(actor_id=user_id, action="intake.file_uploaded", object_id=file_id)]
    )
    session.flush()
    destination = original_path(root, row.storage_key)
    result = file_metadata(row)
    os.link(staged.path, destination)
    try:
        descriptor = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        session.commit()
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return result


class _Attributes(Arguments):
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    size: int | None = Field(default=None, gt=0, le=MAX_FILE_SIZE)


def _receive(
    upload_id: str,
    request: Request,
    identity: _Uploader,
    session: Session,
    file: UploadFile,
    fields: _Attributes,
) -> dict[str, object]:
    root: Path = request.app.state.file_root
    name = _name(file.filename)
    staged = _stage(root, file, name, fields.size, fields.sha256)
    try:
        return _persist_upload(
            session, request, identity, upload_id, root, name, staged
        )
    finally:
        staged.path.unlink(missing_ok=True)


@router.post("/api/v1/intake/{upload_id}/files", status_code=201)
async def upload_file(
    upload_id: str,
    request: Request,
    identity: Annotated[_Uploader, Depends(_preflight)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    # Authenticate before consuming multipart bytes, then recheck after staging.
    content_length = request.headers.get("content-length")
    if (
        content_length
        and content_length.isdecimal()
        and int(content_length) > MAX_FILE_SIZE + 65536
    ):
        raise HTTPException(413, "上传请求过大")
    async with request.form(max_files=1, max_fields=2, max_part_size=256) as form:
        file = form.get("file")
        if not isinstance(file, UploadFile) or len(form) != len(form.multi_items()):
            raise HTTPException(422, "请通过 file 字段上传一份材料")
        try:
            fields = _Attributes.model_validate(
                {k: v for k, v in form.items() if k != "file"}
            )
        except ValidationError as exc:
            raise HTTPException(422, "文件大小或 SHA-256 格式无效") from exc
        return await run_in_threadpool(
            _receive, upload_id, request, identity, session, file, fields
        )


def _download_chunks(stream: BinaryIO) -> Iterator[bytes]:
    with stream:
        while chunk := stream.read(CHUNK_SIZE):
            yield chunk


@router.get("/api/v1/intake/downloads/{token}")
def download(
    token: str,
    request: Request,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> StreamingResponse:
    if len(token) != 43:
        raise HTTPException(404, "下载链接无效或已到期")
    ticket = session.get(IntakeDownload, hashlib.sha256(token.encode()).hexdigest())
    if (
        ticket is None
        or ticket.expires_at <= instant()
        or not authorized(user, ticket.owner_id, ticket.owner_role)
    ):
        raise HTTPException(404, "下载链接无效或已到期")
    row = file_for(session, user, ticket.file_id)
    user_id, owner_role, file_id, expires_at = (
        user.id,
        user.role,
        row.id,
        ticket.expires_at,
    )
    name, media_type, size = row.name, row.media_type, row.size
    key, sha256 = row.storage_key, row.sha256
    root: Path = request.app.state.file_root
    session.rollback()
    try:
        stream = open_verified(root, key, size, sha256)
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "文件暂不可用") from exc
    try:
        current = authenticated(request, session)
        if not authorized(current, user_id, owner_role) or expires_at <= instant():
            raise HTTPException(404, "下载链接无效或已到期")
        file_for(session, current, file_id)
        session.add(
            Audit(actor_id=user_id, action="intake.file_downloaded", object_id=file_id)
        )
        session.commit()
    except BaseException:
        stream.close()
        raise
    return StreamingResponse(
        _download_chunks(stream),
        media_type=media_type,
        headers={
            **NO_STORE,
            "Content-Length": str(size),
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
        },
    )


@router.get("/api/v1/intake/{upload_id}/upload", response_class=HTMLResponse)
def upload_page(
    upload_id: UUID,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> HTMLResponse:
    upload_for(session, user, str(upload_id))
    nonce = secrets.token_urlsafe(18)
    target = escape(f"/api/v1/intake/{upload_id}/files", quote=True)
    return HTMLResponse(
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>InnoGrad 材料收件</title>
<h1>InnoGrad 材料收件</h1>
<form data-target="{target}">
<label>选择材料 <input type="file" name="file" multiple required
 accept=".pdf,.docx,.xlsx,.csv,.png,.jpg,.jpeg"></label>
<button type="submit">上传</button>
</form>
<p><a href="/">登录 InnoGrad</a></p>
<pre role="status" aria-live="polite"></pre>
<script nonce="{nonce}">
const form = document.querySelector('form');
const output = document.querySelector('pre');
const button = form.querySelector('button');
form.addEventListener('submit', async event => {{
  event.preventDefault();
  button.disabled = true;
  output.textContent = '';
  try {{
    const identity = await fetch('/api/v1/me');
    if (!identity.ok) throw new Error('请先登录 InnoGrad，再打开此页面。');
    const {{ csrf_token }} = await identity.json();
    for (const file of form.elements.file.files) {{
      const body = new FormData();
      body.set('file', file);
      const response = await fetch(form.dataset.target, {{
        method: 'POST', body, headers: {{ 'X-CSRF-Token': csrf_token }}
      }});
      const result = await response.json();
      output.textContent += file.name + '：' +
        (response.ok ? '已收件（' + result.file_id + '）' :
         typeof result.detail === 'string' ? result.detail : '上传失败') + '\\n';
    }}
  }} catch (error) {{
    output.textContent += error.message;
  }} finally {{
    button.disabled = false;
  }}
}});
</script></html>""",
        headers={
            **NO_STORE,
            "Content-Security-Policy": (
                f"default-src 'none'; script-src 'nonce-{nonce}'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
            ),
        },
    )
