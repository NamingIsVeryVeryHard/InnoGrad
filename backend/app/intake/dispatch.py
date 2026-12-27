"""Route verified files according to the batch owner's role."""

from . import papers, portfolio, students
from .batches import IntakeContext
from .contracts import Context, Material, Outcome


def process(ctx: Context, materials: list[Material], preview: bool) -> list[Outcome]:
    purpose = ctx.purpose if isinstance(ctx, IntakeContext) else "auto"
    if purpose == "portfolio":
        return portfolio.prepare(ctx, materials)
    if ctx.user.role == "student" and purpose != "student_records":
        return papers.process(ctx, materials, preview)
    if ctx.user.role in {"manager", "teacher"} and purpose != "paper":
        return students.process(ctx, materials, preview)
    return [Outcome("purpose", "failed", "当前身份无法处理该类材料")]


def resolve(ctx: Context, old: Outcome, answer: dict[str, object]) -> Outcome:
    if ctx.user.role == "student":
        return papers.resolve(ctx, old, answer)
    if ctx.user.role in {"manager", "teacher"}:
        return students.resolve(ctx, old, answer)
    return Outcome(old.key, "failed", "当前身份无法处理该类材料")
