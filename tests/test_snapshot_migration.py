from sqlalchemy import create_engine, inspect
from sqlalchemy.ext.asyncio import create_async_engine

from packages.db.models import Base
from packages.db.session import initialize_database
from packages.db.snapshot_migration import allow_repeat_snapshots


def test_sqlite_upgrade_preserves_references_and_allows_repeated_commits():
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        conn.exec_driver_sql("CREATE TABLE repositories (id VARCHAR(36) PRIMARY KEY)")
        conn.exec_driver_sql("""
            CREATE TABLE repository_versions (
                id VARCHAR(36) PRIMARY KEY,
                repository_id VARCHAR(36) NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
                commit_hash VARCHAR(40) NOT NULL,
                branch VARCHAR(100) NOT NULL,
                processed_at DATETIME,
                status VARCHAR(50) NOT NULL,
                embedding_model VARCHAR(100),
                embedding_dimension INTEGER,
                CONSTRAINT uq_repo_version UNIQUE (repository_id, commit_hash)
            )
        """)
        conn.exec_driver_sql("""
            CREATE TABLE files (id VARCHAR(36) PRIMARY KEY,
                repository_version_id VARCHAR(36) REFERENCES repository_versions(id) ON DELETE CASCADE)
        """)
        conn.exec_driver_sql("INSERT INTO repositories VALUES ('repo')")
        conn.exec_driver_sql("""
            INSERT INTO repository_versions (id, repository_id, commit_hash, branch, status)
            VALUES ('original', 'repo', 'commit', 'main', 'COMPLETED')
        """)
        conn.exec_driver_sql("INSERT INTO files VALUES ('source', 'original')")

        allow_repeat_snapshots(conn)
        allow_repeat_snapshots(conn)
        conn.exec_driver_sql("""
            INSERT INTO repository_versions (id, repository_id, commit_hash, branch, status)
            VALUES ('replacement', 'repo', 'commit', 'main', 'COMPLETED')
        """)
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM repository_versions").scalar() == 2
        assert conn.exec_driver_sql("SELECT repository_version_id FROM files").scalar() == "original"
        assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
        assert inspect(conn).get_indexes("repository_versions")[0]["name"] == "idx_versions_repository_status_processed"


async def test_sqlite_startup_adds_provenance_without_guessing():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            await conn.exec_driver_sql("ALTER TABLE repository_versions DROP COLUMN embedding_provider")
            await conn.exec_driver_sql("ALTER TABLE code_chunks DROP COLUMN embedding_provider")
            await conn.exec_driver_sql("""
                INSERT INTO repositories (id, github_url, owner, name, default_branch, is_private, created_at)
                VALUES ('repo', 'https://github.com/a/b', 'a', 'b', 'main', 0, CURRENT_TIMESTAMP)
            """)
            await conn.exec_driver_sql("""
                INSERT INTO repository_versions (id, repository_id, commit_hash, branch, status, embedding_model)
                VALUES ('legacy', 'repo', 'old', 'main', 'COMPLETED', 'models/gemini-embedding-2')
            """)
        await initialize_database(engine)
        await initialize_database(engine)
        async with engine.connect() as conn:
            result = await conn.exec_driver_sql(
                "SELECT embedding_model, embedding_provider FROM repository_versions WHERE id = 'legacy'"
            )
            assert result.one() == ("models/gemini-embedding-2", None)
            columns = await conn.exec_driver_sql("PRAGMA table_info(code_chunks)")
            assert {row[1]: row[2] for row in columns}["embedding"] == "TEXT"
    finally:
        await engine.dispose()
