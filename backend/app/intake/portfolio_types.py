from typing import Literal

from pydantic import Field

from ..mcp.contracts import Arguments

Action = Literal[
    "create", "update", "duplicate", "review", "skip", "applied", "rolled_back"
]
Kind = Literal[
    "paper",
    "acceptance",
    "resume",
    "proposal",
    "progress",
    "practice",
    "award",
    "transcript",
    "roster",
    "unknown",
]


class Citation(Arguments):
    field: str
    quote: str
    page_number: int | None = None
    paragraph_id: str | None = None
    row: int | None = None
    sheet: str | None = None


class Document(Arguments):
    kind: Kind
    title: str
    fields: dict[str, str]
    evidence: list[Citation]
    weak_identity: bool = False
    problem: str | None = None


class Owner(Arguments):
    student_number: str
    name: str
    student_id: str | None = None
    version: int | None = None
    author_order: int | None = None


class Proposal(Document):
    key: str
    file_id: str
    sha256: str
    students: list[Owner] = Field(default_factory=list)
    candidates: list[Owner] = Field(default_factory=list)
    action: Action = "review"
    reason: str = ""
    revision: str = ""
    confirmed_numbers: list[str] = Field(default_factory=list)
    profile_updates: dict[str, str] = Field(default_factory=dict)
