from sqlalchemy import Connection, inspect

from packages.db.models import RepositoryVersion


def allow_repeat_snapshots(connection: Connection) -> None:
    """Upgrade the original one-snapshot-per-commit schema in place."""
    name = RepositoryVersion.__tablename__
    constraints = [
        constraint["name"]
        for constraint in inspect(connection).get_unique_constraints(name)
        if set(constraint["column_names"]) == {"repository_id", "commit_hash"}
    ]
    if not constraints:
        return

    if connection.dialect.name == "postgresql":
        for constraint in constraints:
            quoted = connection.dialect.identifier_preparer.quote(constraint)
            connection.exec_driver_sql(f"ALTER TABLE repository_versions DROP CONSTRAINT {quoted}")
    elif connection.dialect.name == "sqlite":
        # The SQLite engine uses the default foreign_keys=OFF. With enforcement
        # enabled, dropping the parent table here could cascade into existing evidence.
        if connection.exec_driver_sql("PRAGMA foreign_keys").scalar():
            raise RuntimeError("Snapshot upgrade requires SQLite foreign keys to be disabled on the migration connection")
        has_provider = any(
            column["name"] == "embedding_provider" for column in inspect(connection).get_columns(name)
        )
        connection.exec_driver_sql("""
            CREATE TABLE repository_versions_upgrade (
                id VARCHAR(36) NOT NULL PRIMARY KEY,
                repository_id VARCHAR(36) NOT NULL REFERENCES repositories(id) ON DELETE CASCADE,
                commit_hash VARCHAR(40) NOT NULL,
                branch VARCHAR(100) NOT NULL,
                processed_at DATETIME,
                status VARCHAR(50) NOT NULL,
                embedding_model VARCHAR(100),
                embedding_dimension INTEGER,
                embedding_provider VARCHAR(32)
            )
        """)
        provider = "embedding_provider" if has_provider else "NULL"
        connection.exec_driver_sql(f"""
            INSERT INTO repository_versions_upgrade
                (id, repository_id, commit_hash, branch, processed_at, status,
                 embedding_model, embedding_dimension, embedding_provider)
            SELECT id, repository_id, commit_hash, branch, processed_at, status,
                   embedding_model, embedding_dimension, {provider}
            FROM repository_versions
        """)
        connection.exec_driver_sql("DROP TABLE repository_versions")
        connection.exec_driver_sql("ALTER TABLE repository_versions_upgrade RENAME TO repository_versions")
        if connection.exec_driver_sql("PRAGMA foreign_key_check(repository_versions)").first():
            raise RuntimeError("Snapshot upgrade found repository versions without a repository")

    for index in RepositoryVersion.__table__.indexes:
        index.create(connection, checkfirst=True)
