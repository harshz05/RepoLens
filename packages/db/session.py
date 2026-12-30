import asyncio
import os
from typing import AsyncGenerator
from sqlalchemy import Connection, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine, AsyncSession, async_sessionmaker
from packages.db.models import Base
from packages.db.snapshot_migration import allow_repeat_snapshots
from packages.db.postgres_migration import SCHEMA_REVISION, migrate_postgres
from packages.db.job_migration import initialize_job_queue

def production() -> bool:
    return os.getenv("REPOLENS_ENV") == "production"


def database_url() -> str:
    url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./repolens_dev.db")
    if production():
        try:
            parsed = make_url(url)
        except ArgumentError:
            raise RuntimeError("Invalid production DATABASE_URL") from None
        if (parsed.drivername != "postgresql+asyncpg" or not parsed.host or not parsed.database
                or parsed.username not in {"repolens_app", "repolens_migrator"}
                or not parsed.password or parsed.password.startswith("replace-")):
            raise RuntimeError("Production requires an authenticated RepoLens PostgreSQL role")
    return url


DATABASE_URL = database_url()

# If sqlite, set connect_args
connect_args = {}
if make_url(DATABASE_URL).get_backend_name() == "sqlite":
    connect_args = {"check_same_thread": False}

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    future=True,
    connect_args=connect_args,
    hide_parameters=True,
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


async def check_database() -> None:
    async with asyncio.timeout(3), engine.connect() as conn:
        if conn.dialect.name != "postgresql":
            await conn.exec_driver_sql("SELECT 1")
            return
        ready = await conn.exec_driver_sql(f"""
            SELECT (SELECT max(revision) FROM repolens_schema_revisions) = {SCHEMA_REVISION}
                AND to_regtype('vector') IS NOT NULL
                AND has_table_privilege(current_user, 'background_jobs', 'SELECT')
        """)
        if not ready.scalar_one():
            raise RuntimeError("RepoLens PostgreSQL schema is not ready")


async def start_runtime() -> None:
    if not production():
        await init_db()
        return
    if make_url(DATABASE_URL).username != "repolens_app":
        raise RuntimeError("Production API and worker require the runtime database role")
    try:
        await check_database()
    except Exception:
        raise RuntimeError("PostgreSQL is unavailable or the RepoLens schema needs migration") from None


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
