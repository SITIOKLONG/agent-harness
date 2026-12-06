from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import settings
from .models import Base, ProjectQueue

engine = create_async_engine(settings.database_url, pool_pre_ping=True)
Session: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_session() -> AsyncSession:
    return Session()


async def lock_project(session, project: str) -> None:
    # The upsert serializes claims and edits for this project in either database.
    insert = sqlite_insert if session.bind.dialect.name == "sqlite" else pg_insert
    await session.execute(insert(ProjectQueue).values(project=project).on_conflict_do_update(
        index_elements=[ProjectQueue.project], set_={"project": project},
    ))
