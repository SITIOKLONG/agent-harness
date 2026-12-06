from __future__ import annotations

from sqlalchemy import inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import settings
from .models import Base, ProjectQueue

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
Session: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(_initialize_schema)


def _initialize_schema(conn) -> None:
    if conn.dialect.name == "postgresql":
        # Serialize the startup DDL for API processes sharing this database.
        conn.exec_driver_sql("SELECT pg_advisory_xact_lock(672204376455424810)")
    Base.metadata.create_all(conn)
    if conn.dialect.name == "postgresql":
        # Software review lenses include both the full lens name and its provider.
        lens = next(c for c in inspect(conn).get_columns("verdicts") if c["name"] == "lens")
        if getattr(lens["type"], "length", None) is not None:
            conn.exec_driver_sql("ALTER TABLE verdicts ALTER COLUMN lens TYPE TEXT")
    # create_all only adds tables. The first RSI schema predates explicit
    # gate-based acceptance; those existing milestones must retain manual review.
    flag = next((column for column in inspect(conn).get_columns("rsi_work")
                 if column["name"] == "gate_accept"), None)
    if flag is None:
        conn.exec_driver_sql("ALTER TABLE rsi_work ADD COLUMN gate_accept BOOLEAN NOT NULL DEFAULT FALSE")
    elif flag.get("default") is None and conn.dialect.name == "postgresql":
        # Permit an older writer to omit the column after an additive upgrade.
        conn.exec_driver_sql("ALTER TABLE rsi_work ALTER COLUMN gate_accept SET DEFAULT FALSE")


async def get_session() -> AsyncSession:
    return Session()


async def lock_project(session, project: str) -> None:
    # The upsert serializes claims and edits for this project in either database.
    insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
    await session.execute(insert(ProjectQueue).values(project=project).on_conflict_do_update(
        index_elements=[ProjectQueue.project], set_={"project": project},
    ))
