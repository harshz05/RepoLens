from sqlalchemy import Connection, text
from sqlalchemy.exc import DBAPIError

from packages.db.models import Base, RepositoryVersion
from packages.db.snapshot_migration import allow_repeat_snapshots
from packages.db.job_migration import initialize_job_queue


SCHEMA_REVISION = 2
_MIGRATION_LOCK = 614802301


def migrate_postgres(connection: Connection) -> None:
    """Bootstrap or upgrade the schema inside the caller's PostgreSQL transaction."""
    connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _MIGRATION_LOCK})
    if not connection.execute(text("""
        SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')
               AND to_regtype('vector') IS NOT NULL
    """)).scalar_one():
        raise RuntimeError("Install the PostgreSQL vector extension and make it visible on the search path")

    revision_table = connection.exec_driver_sql(
        "SELECT to_regclass('repolens_schema_revisions')"
    ).scalar_one()
    if revision_table is not None:
        revision = connection.exec_driver_sql("SELECT max(revision) FROM repolens_schema_revisions").scalar_one()
        if revision == SCHEMA_REVISION:
            return
        if revision == 1:
            initialize_job_queue(connection)
            _record_revision(connection)
            return
        raise RuntimeError(f"Unsupported RepoLens PostgreSQL schema revision: {revision}")

    Base.metadata.create_all(connection)
    for statement in (
        "ALTER TABLE repository_versions ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(100)",
        "ALTER TABLE repository_versions ADD COLUMN IF NOT EXISTS embedding_dimension INTEGER",
        "ALTER TABLE repository_versions ADD COLUMN IF NOT EXISTS embedding_provider VARCHAR(32)",
        "ALTER TABLE symbols ADD COLUMN IF NOT EXISTS metadata_json TEXT",
        "ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS symbol_fqn TEXT",
        "ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS language VARCHAR(50) NOT NULL DEFAULT ''",
        "ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(100)",
        "ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS embedding_dimension INTEGER",
        "ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS embedding_provider VARCHAR(32)",
        "ALTER TABLE code_chunks ADD COLUMN IF NOT EXISTS embedding vector",
    ):
        connection.exec_driver_sql(statement)

    column_type = connection.exec_driver_sql("""
        SELECT format_type(atttypid, atttypmod)
        FROM pg_attribute WHERE attrelid = 'code_chunks'::regclass
          AND attname = 'embedding' AND NOT attisdropped
    """).scalar_one()
    if column_type != "vector":
        if column_type != "text" and not column_type.startswith("vector("):
            raise RuntimeError(f"Unsupported PostgreSQL embedding type: {column_type}")
        try:
            connection.exec_driver_sql(
                "ALTER TABLE code_chunks ALTER COLUMN embedding TYPE vector USING embedding::vector"
            )
        except DBAPIError as exc:
            raise RuntimeError("Legacy embeddings could not be converted to native PostgreSQL vectors") from exc

    connection.exec_driver_sql("""
        UPDATE code_chunks SET embedding_dimension = vector_dims(embedding)
        WHERE embedding IS NOT NULL AND embedding_dimension IS NULL
    """)
    connection.exec_driver_sql("""
        ALTER TABLE code_chunks ADD CONSTRAINT ck_chunks_embedding_dimension
        CHECK (embedding IS NULL OR
               (embedding_dimension IS NOT NULL AND vector_dims(embedding) = embedding_dimension))
    """)

    allow_repeat_snapshots(connection)
    for index in RepositoryVersion.__table__.indexes:
        index.create(connection, checkfirst=True)
    connection.exec_driver_sql("""
        CREATE TABLE repolens_schema_revisions (
            revision INTEGER PRIMARY KEY,
            applied_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    initialize_job_queue(connection)
    _record_revision(connection)


def _record_revision(connection: Connection) -> None:
    connection.execute(
        text("INSERT INTO repolens_schema_revisions (revision) VALUES (:revision)"),
        {"revision": SCHEMA_REVISION},
    )
