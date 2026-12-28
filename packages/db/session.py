import os
from typing import AsyncGenerator
from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine, AsyncSession, async_sessionmaker
from packages.db.models import Base
from packages.db.snapshot_migration import allow_repeat_snapshots
from packages.db.postgres_migration import migrate_postgres
from packages.db.job_migration import initialize_job_queue

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./repolens_dev.db")

# If sqlite, set connect_args
connect_args = {}
if "sqlite" in DATABASE_URL:
    connect_args = {"check_same_thread": False}

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    future=True,
    connect_args=connect_args,
)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

async def init_db() -> None:
    await initialize_database(engine)


async def initialize_database(database_engine: AsyncEngine) -> None:
    async with database_engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            # SQLite's legacy driver mode otherwise leaves initial DDL outside the transaction.
            await conn.exec_driver_sql("BEGIN IMMEDIATE")
        if conn.dialect.name == "postgresql":
            await conn.run_sync(migrate_postgres)
            return
        await conn.run_sync(Base.metadata.create_all)
        if conn.dialect.name == "sqlite":
            await conn.run_sync(_upgrade_sqlite)
        await conn.run_sync(initialize_job_queue)


def _upgrade_sqlite(connection: Connection) -> None:
    columns_by_table = {
        "repository_versions": (
            ("embedding_model", "VARCHAR(100)"), ("embedding_dimension", "INTEGER"),
            ("embedding_provider", "VARCHAR(32)"),
        ),
        "code_chunks": (
            ("symbol_fqn", "TEXT"), ("language", "VARCHAR(50) DEFAULT ''"),
            ("embedding_model", "VARCHAR(100)"), ("embedding_dimension", "INTEGER"),
            ("embedding_provider", "VARCHAR(32)"), ("embedding", "TEXT"),
        ),
        "symbols": (("metadata_json", "TEXT"),),
    }
    inspector = inspect(connection)
    for table, additions in columns_by_table.items():
        existing = {column["name"] for column in inspector.get_columns(table)}
        for name, definition in additions:
            if name not in existing:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
    allow_repeat_snapshots(connection)

async def get_async_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency for obtaining async DB sessions."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        finally:
            await session.close()
