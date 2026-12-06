import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from swarm import db
from swarm.models import RsiWork


@pytest.mark.asyncio
async def test_populated_rsi_schema_adds_safe_acceptance_default(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'old.db'}")
    monkeypatch.setattr(db, "engine", engine)
    try:
        async with engine.begin() as conn:
            # Existing a9a32d9 roadmap table had no gate_accept flag.
            await conn.execute(text("""
                CREATE TABLE rsi_work (
                    campaign_id VARCHAR(32) NOT NULL, key VARCHAR(40) NOT NULL,
                    title TEXT NOT NULL, acceptance TEXT NOT NULL, priority INTEGER NOT NULL,
                    depends_on JSON NOT NULL, blocker BOOLEAN NOT NULL, status VARCHAR(20) NOT NULL,
                    run_id VARCHAR(32), evidence JSON NOT NULL, created_at DATETIME NOT NULL,
                    PRIMARY KEY (campaign_id, key)
                )
            """))
            await conn.execute(text("""
                INSERT INTO rsi_work VALUES (
                    'old-campaign', 'first', 'Preserve scope', 'Existing review criteria', 81,
                    '[]', FALSE, 'review', 'previous-candidate', '{"verified":["old-test"]}', CURRENT_TIMESTAMP
                )
            """))
        await db.init_db()
        async with async_sessionmaker(engine)() as session:
            row = await session.get(RsiWork, ("old-campaign", "first"))
            assert row.gate_accept is False and row.status == "review"
            assert row.evidence == {"verified": ["old-test"]}
            row.gate_accept = True
            await session.commit()
        await db.init_db()
        async with async_sessionmaker(engine)() as session:
            row = await session.get(RsiWork, ("old-campaign", "first"))
            assert row.gate_accept is True
            await session.execute(text("""
                INSERT INTO rsi_work (
                    campaign_id, key, title, acceptance, priority, depends_on, blocker, status, evidence, created_at
                ) VALUES (
                    'old-campaign', 'second', 'Legacy writer', 'Same contract', 15,
                    '[]', FALSE, 'pending', '{}', CURRENT_TIMESTAMP
                )
            """))
            await session.commit()
            new = await session.get(RsiWork, ("old-campaign", "second"))
            assert new.gate_accept is False
        async with engine.connect() as conn:
            columns = await conn.run_sync(lambda sync: inspect(sync).get_columns("rsi_work"))
        assert [c["name"] for c in columns].count("gate_accept") == 1
    finally:
        await engine.dispose()


def test_software_review_lens_can_store_every_configured_provider_label():
    from sqlalchemy.dialects import postgresql
    from swarm.models import VerdictRow
    from swarm.roles.red_team import SOFTWARE_LENSES

    size = getattr(VerdictRow.__table__.c.lens.type.dialect_impl(postgresql.dialect()), "length", None)
    for lens in SOFTWARE_LENSES:
        for provider in ("deepseek", "codex"):
            assert size is None or len(f"{lens}/{provider}") <= size
