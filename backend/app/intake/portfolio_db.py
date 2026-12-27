from sqlalchemy import JSON, Boolean, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class PortfolioWork(Base):
    __tablename__ = "portfolio_works"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[str] = mapped_column(String(40))


class PortfolioAlias(Base):
    __tablename__ = "portfolio_aliases"
    __table_args__ = (Index("ix_portfolio_aliases_work", "work_id"),)

    alias: Mapped[str] = mapped_column(String(64), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("portfolio_works.id"))


class PortfolioContribution(Base):
    """What one source says about one student's work. Revoked rows remain as receipts."""

    __tablename__ = "portfolio_contributions"
    __table_args__ = (
        UniqueConstraint("job_id", "item_key", "student_number"),
        Index("ix_portfolio_contributions_student", "student_id", "revoked_at"),
        Index("ix_portfolio_contributions_work", "work_id", "revoked_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("portfolio_works.id"))
    student_id: Mapped[str | None] = mapped_column(ForeignKey("student_records.id"))
    student_number: Mapped[str] = mapped_column(String(100))
    job_id: Mapped[str] = mapped_column(ForeignKey("intake_jobs.id"))
    item_key: Mapped[str] = mapped_column(String(300))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    file_id: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(Text)
    author_order: Mapped[int | None]
    fields: Mapped[dict[str, str]] = mapped_column(JSON)
    evidence: Mapped[list[dict[str, object]]] = mapped_column(JSON)
    aliases: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40))
    revoked_at: Mapped[str | None] = mapped_column(String(40))


class PortfolioProfileEffect(Base):
    """Profile values before and after one roster item. Never overwritten."""

    __tablename__ = "portfolio_profile_effects"
    __table_args__ = (
        UniqueConstraint("job_id", "item_key"),
        Index("ix_portfolio_profile_effects_student", "student_id", "reverted_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    student_id: Mapped[str] = mapped_column(String(36))
    student_number: Mapped[str] = mapped_column(String(100))
    job_id: Mapped[str] = mapped_column(ForeignKey("intake_jobs.id"))
    item_key: Mapped[str] = mapped_column(String(300))
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    file_id: Mapped[str] = mapped_column(String(100))
    sha256: Mapped[str] = mapped_column(String(64))
    created: Mapped[bool] = mapped_column(Boolean)
    before: Mapped[dict[str, dict[str, str | None]]] = mapped_column(JSON)
    after: Mapped[dict[str, str]] = mapped_column(JSON)
    evidence: Mapped[list[dict[str, object]]] = mapped_column(JSON)
    created_at: Mapped[str] = mapped_column(String(40))
    reverted_at: Mapped[str | None] = mapped_column(String(40))
