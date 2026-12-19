import asyncio
import re
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

_DOI = re.compile(
    r"(?:https?://doi\.org/)?(10\.[0-9]{4,9}/[-._;()/:a-z0-9]+)",
    re.IGNORECASE | re.ASCII,
)


class _Work(BaseModel):
    DOI: str
    title: list[str]


class _CrossrefResponse(BaseModel):
    message: _Work


def parse_doi(value: str) -> str | None:
    match = _DOI.fullmatch(value.strip())
    if not match or len(value) > 300:
        return None
    doi = match[1]
    if any(part in {"", ".", ".."} for part in doi.split("/")):
        return None
    return doi


async def crossref_title(doi: str) -> str | None:
    url = f"https://api.crossref.org/works/{quote(doi)}"
    body = bytearray()
    try:
        async with (
            asyncio.timeout(5),
            httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=3
            ) as client,
            client.stream(
                "GET", url, headers={"Accept-Encoding": "identity"}
            ) as response,
        ):
            if response.status_code != 200:
                return None
            if response.headers.get("content-encoding", "identity") != "identity":
                return None
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > 512 * 1024:
                    return None
                body.extend(chunk)
        work = _CrossrefResponse.model_validate_json(body).message
    except (httpx.HTTPError, TimeoutError, ValidationError):
        return None
    if work.DOI.casefold() != doi.casefold() or not work.title:
        return None
    title = work.title[0].strip()
    return title if 0 < len(title) <= 2000 else None
