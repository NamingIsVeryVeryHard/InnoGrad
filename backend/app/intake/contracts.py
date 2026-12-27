"""Immutable inputs to a batch, and the outcomes saved for a later client."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ..materials.parsing import AttachmentText
from ..mcp.contracts import Context


@dataclass(frozen=True)
class Material:
    file_id: str
    name: str
    media_type: str
    storage_key: str
    sha256: str
    size: int
    blocks: list[AttachmentText]


@dataclass(frozen=True)
class Outcome:
    key: str
    status: Literal["done", "skipped", "needs_input", "failed"]
    summary: str
    data: dict[str, object] = field(default_factory=dict)


Processor = Callable[[Context, list[Material], bool], list[Outcome]]
Resolver = Callable[[Context, Outcome, dict[str, object]], Outcome]
