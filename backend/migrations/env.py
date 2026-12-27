from alembic import context
from app.db import Base, connect
from app.intake import batches, paper_store, portfolio_db, roster_store, students
from app.mcp import auth, commands, grants

# Import feature model declarations for Alembic without constructing the ASGI app.
__all__ = [
    "auth",
    "batches",
    "commands",
    "grants",
    "paper_store",
    "portfolio_db",
    "roster_store",
    "students",
]

config = context.config
engine, _ = connect()
if context.is_offline_mode():
    context.configure(
        url=str(engine.url), target_metadata=Base.metadata, literal_binds=True
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=Base.metadata, compare_type=True
        )
        with context.begin_transaction():
            context.run_migrations()
