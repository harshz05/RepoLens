"""Opt-in tests against a disposable PostgreSQL 16 database with pgvector."""

import asyncio
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api.app.main import app
from packages.code_intel.embeddings.provider import DeterministicLocalEmbeddingProvider, EmbeddingProviderError
from packages.code_intel.models import EmbeddingVersionMismatchError
from packages.code_intel.retrieval.semantic_search import SemanticSearcher
from packages.db.jobs import LeaseLost, claim_job, enqueue_job, queue_clock
from packages.db.models import AnalysisRun, AuditRun, BackgroundJob, Base, CodeChunk, File, FileContent, Repository, RepositoryVersion, Symbol
from packages.db.session import get_async_session, initialize_database
from packages.db.snapshots import latest_completed_snapshot
from services.worker import ingestion_worker
from services.worker.runner import run_one_job


POSTGRES_URL = os.getenv("REPOLENS_PG_TEST_URL")
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="requires a disposable PostgreSQL 16 service")


@pytest.fixture
async def postgres(monkeypatch):
    url = make_url(POSTGRES_URL)
    if url.drivername != "postgresql+asyncpg" or url.database != "repolens_test":
        pytest.fail("REPOLENS_PG_TEST_URL must target a disposable postgresql+asyncpg database named repolens_test")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    control = create_async_engine(url)
    schema = f"test_{uuid4().hex}"
    isolated = None
    created = False
    try:
        async with control.begin() as conn:
            assert (await conn.exec_driver_sql("SELECT current_database()")).scalar_one() == "repolens_test"
            version = (await conn.exec_driver_sql("SHOW server_version_num")).scalar_one()
            assert int(version) // 10000 == 16
            assert (await conn.exec_driver_sql("SELECT to_regclass('public.repositories')")).scalar_one() is None
            await conn.exec_driver_sql("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
            extension = (await conn.exec_driver_sql(
                "SELECT extversion FROM pg_extension WHERE extname = 'vector'"
            )).scalar_one()
            await conn.exec_driver_sql(f"CREATE SCHEMA {schema}")
            created = True
        print(f"PostgreSQL server_version_num={version}, pgvector={extension}")
        isolated = create_async_engine(url, connect_args={"server_settings": {"search_path": f"{schema},public"}})
        yield isolated, async_sessionmaker(isolated, expire_on_commit=False, autoflush=False)
    finally:
        if isolated is not None:
            await isolated.dispose()
        if created:
            async with control.begin() as conn:
                await conn.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")
        await control.dispose()


async def seed_evidence(sessions, *, typed=True):
    provider = DeterministicLocalEmbeddingProvider(dimension=3)
    async with sessions() as db:
        repo = Repository(id="repo", owner="example", name="project", github_url="https://github.com/example/project")
        version = RepositoryVersion(id="snapshot", repository_id=repo.id, commit_hash="a" * 40, branch="main",
                                    status="COMPLETED", embedding_model=provider.model_name, embedding_dimension=3,
                                    embedding_provider=provider.provider_id if typed else None)
        file = File(id="file", repository_version_id=version.id, path="main.py", language="python",
                    line_count=2, byte_size=21, sha256_hash="0" * 64)
        symbol = Symbol(id="symbol", file_id=file.id, name="run", fully_qualified_name="main.py::run", kind="function",
                        start_line=1, end_line=2, start_col=0, end_col=12)
        chunk = CodeChunk(id="chunk", file_id=file.id, symbol_id=symbol.id, start_line=1, end_line=2,
                          content="def run():\n    pass\n", token_count=4, embedding_model=provider.model_name,
                          embedding_dimension=3, embedding_provider=provider.provider_id if typed else None,
                          embedding=[0.25, -0.5, 0.75])
        db.add(repo)
        await db.flush()
        db.add(version)
        await db.flush()
        db.add(file)
        await db.flush()
        db.add_all([symbol, FileContent(file_id=file.id, content=chunk.content)])
        await db.flush()
        db.add(chunk)
        await db.commit()
    return provider


async def embedding_column(conn):
    return (await conn.exec_driver_sql("""
        SELECT format_type(atttypid, atttypmod) FROM pg_attribute
        WHERE attrelid = 'code_chunks'::regclass AND attname = 'embedding'
    """)).scalar_one()


async def test_postgres_initialization_requires_visible_vector_extension(postgres):
    engine, _ = postgres
    async with engine.connect() as conn:
        schema = (await conn.exec_driver_sql("SELECT current_schema()")).scalar_one()
    without_vector = create_async_engine(engine.url, connect_args={"server_settings": {"search_path": schema}})
    try:
        with pytest.raises(RuntimeError, match="vector extension"):
            await initialize_database(without_vector)
        async with without_vector.connect() as conn:
            assert (await conn.exec_driver_sql("SELECT to_regclass('repositories')")).scalar_one() is None
    finally:
        await without_vector.dispose()


async def test_postgres_fresh_initialization_and_native_vectors(postgres):
    engine, sessions = postgres
    await asyncio.gather(initialize_database(engine), initialize_database(engine))
    provider = await seed_evidence(sessions)
    async with engine.connect() as conn:
        assert await embedding_column(conn) == "vector"
        assert (await conn.exec_driver_sql("SELECT vector_dims(embedding) FROM code_chunks")).scalar_one() == 3
        assert (await conn.exec_driver_sql("SELECT revision FROM repolens_schema_revisions")).scalar_one() == 2
    async with sessions() as db:
        chunk = await db.get(CodeChunk, "chunk")
        snapshot = await db.get(RepositoryVersion, "snapshot")
        assert chunk.embedding == pytest.approx([0.25, -0.5, 0.75])
        assert (chunk.embedding_provider, chunk.embedding_model, chunk.embedding_dimension) == (
            snapshot.embedding_provider, snapshot.embedding_model, snapshot.embedding_dimension,
        ) == ("deterministic", provider.model_name, 3)
        assert len(await SemanticSearcher.search(db, "snapshot", "run", provider=provider)) == 1
        chunk.embedding_dimension = 4
        with pytest.raises(IntegrityError, match="ck_chunks_embedding_dimension"):
            await db.commit()
        await db.rollback()
        with pytest.raises(EmbeddingVersionMismatchError):
            await SemanticSearcher.search(db, "snapshot", "run", provider=DeterministicLocalEmbeddingProvider(dimension=4))


async def test_postgres_reindex_replaces_native_vectors_as_one_collection(postgres):
    engine, sessions = postgres
    await initialize_database(engine)
    await seed_evidence(sessions, typed=False)

    class InvalidResponse(DeterministicLocalEmbeddingProvider):
        def embed_documents(self, items):
            return [[0.1]]

    async with sessions() as writer:
        with pytest.raises(EmbeddingProviderError):
            await ingestion_worker.reindex_repository_version("snapshot", writer, InvalidResponse(dimension=4))
        await writer.rollback()
    async with sessions() as reader:
        assert (await reader.get(RepositoryVersion, "snapshot")).embedding_provider is None
        assert (await reader.get(CodeChunk, "chunk")).embedding == pytest.approx([0.25, -0.5, 0.75])

    provider = DeterministicLocalEmbeddingProvider(dimension=4)
    async with sessions() as writer:
        assert await ingestion_worker.reindex_repository_version("snapshot", writer, provider) == 1
    async with sessions() as reader:
        assert (await reader.get(RepositoryVersion, "snapshot")).embedding_dimension == 4
        chunk = await reader.get(CodeChunk, "chunk")
        assert chunk.embedding_provider == "deterministic" and len(chunk.embedding) == 4
        assert len(await SemanticSearcher.search(reader, "snapshot", "run", provider=provider)) == 1


async def make_legacy(engine, sessions):
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    provider = await seed_evidence(sessions, typed=False)
    async with engine.begin() as conn:
        await conn.exec_driver_sql("ALTER TABLE code_chunks ALTER COLUMN embedding TYPE text USING embedding::text")
        await conn.exec_driver_sql("ALTER TABLE code_chunks DROP COLUMN embedding_provider")
        await conn.exec_driver_sql("ALTER TABLE repository_versions DROP COLUMN embedding_provider")
        await conn.exec_driver_sql("ALTER TABLE symbols DROP COLUMN metadata_json")
        await conn.exec_driver_sql("DROP INDEX idx_versions_repository_status_processed")
        await conn.exec_driver_sql("""
            ALTER TABLE repository_versions ADD CONSTRAINT legacy_commit_uq UNIQUE (repository_id, commit_hash)
        """)
        assert await embedding_column(conn) == "text"
    return provider


async def test_postgres_populated_upgrade_preserves_evidence(postgres):
    engine, sessions = postgres
    provider = await make_legacy(engine, sessions)
    await initialize_database(engine)
    await initialize_database(engine)
    async with engine.connect() as conn:
        assert await embedding_column(conn) == "vector"
        records = (await conn.exec_driver_sql("""
            SELECT r.id, v.id, f.id, s.id, c.id, fc.content, vector_dims(c.embedding)
            FROM code_chunks c JOIN symbols s ON s.id = c.symbol_id
                 JOIN files f ON f.id = c.file_id AND f.id = s.file_id
                 JOIN file_contents fc ON fc.file_id = f.id
                 JOIN repository_versions v ON v.id = f.repository_version_id
                 JOIN repositories r ON r.id = v.repository_id
        """)).all()
        assert records == [("repo", "snapshot", "file", "symbol", "chunk", "def run():\n    pass\n", 3)]
        assert (await conn.exec_driver_sql("SELECT count(*) FROM repolens_schema_revisions")).scalar_one() == 1
    async with sessions() as db:
        chunk = await db.get(CodeChunk, "chunk")
        assert chunk.embedding == pytest.approx([0.25, -0.5, 0.75])
        assert chunk.embedding_provider is None
        with pytest.raises(EmbeddingVersionMismatchError, match="unknown or incompatible"):
            await SemanticSearcher.search(db, "snapshot", "run", provider=provider)
        db.add(RepositoryVersion(repository_id="repo", commit_hash="a" * 40, branch="main", status="COMPLETED"))
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(RepositoryVersion)) == 2


@pytest.mark.parametrize("invalid", ["encoding", "dimension"])
async def test_postgres_failed_upgrade_rolls_back(postgres, invalid):
    engine, sessions = postgres
    await make_legacy(engine, sessions)
    async with engine.begin() as conn:
        if invalid == "encoding":
            await conn.exec_driver_sql("UPDATE code_chunks SET embedding = 'bad legacy data'")
        else:
            await conn.exec_driver_sql("UPDATE code_chunks SET embedding_dimension = 2")
    with pytest.raises((RuntimeError, IntegrityError), match="Legacy embeddings|ck_chunks_embedding_dimension"):
        await initialize_database(engine)
    async with engine.connect() as conn:
        assert await embedding_column(conn) == "text"
        assert (await conn.exec_driver_sql("SELECT to_regclass('repolens_schema_revisions')")).scalar_one() is None
        assert (await conn.exec_driver_sql("SELECT count(*) FROM code_chunks WHERE id = 'chunk'")).scalar_one() == 1
        assert (await conn.exec_driver_sql(
            "SELECT count(*) FROM pg_constraint WHERE conrelid = 'repository_versions'::regclass AND conname = 'legacy_commit_uq'"
        )).scalar_one() == 1
        assert (await conn.exec_driver_sql("""
            SELECT count(*) FROM pg_attribute WHERE attrelid = 'code_chunks'::regclass
              AND attname = 'embedding_provider' AND NOT attisdropped
        """)).scalar_one() == 0


async def test_postgres_concurrent_publication_isolates_and_rolls_back(postgres, tmp_path: Path, monkeypatch):
    engine, sessions = postgres
    await initialize_database(engine)
    await seed_evidence(sessions)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    (tmp_path / "new.py").write_text("def next_version():\n    return 42\n", encoding="utf-8")
    subprocess.run(["git", "add", "new.py"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.name=RepoLens", "-c", "user.email=test@example.invalid",
                    "commit", "-qm", "Fixture"], cwd=tmp_path, check=True)
    async with sessions() as db:
        (await db.get(Repository, "repo")).github_url = tmp_path.as_uri()
        db.add(Repository(id="other", owner="example", name="other", github_url="https://github.com/example/other"))
        for name in ("good", "bad"):
            db.add(RepositoryVersion(id=name, repository_id="repo", commit_hash=f"pending-{name}", branch="main"))
            await db.flush()
            db.add(AnalysisRun(id=f"run-{name}", repository_version_id=name))
        await db.commit()

    ready = {name: asyncio.Event() for name in ("run-good", "run-bad")}
    proceed = asyncio.Event()
    original_emit = ingestion_worker.emit_progress

    async def pause_publication(db, run, step, progress, details):
        if step == "COMPLETED":
            await db.flush()
            ready[run.id].set()
            await proceed.wait()
            if run.id == "run-bad":
                raise RuntimeError("injected publication failure")
        await original_emit(db, run, step, progress, details)

    async def execute(run_id):
        async with sessions() as db:
            await ingestion_worker.run_ingestion_pipeline(run_id, db)

    async def request_db():
        async with sessions() as db:
            yield db

    monkeypatch.setattr(ingestion_worker, "emit_progress", pause_publication)
    monkeypatch.setitem(app.dependency_overrides, get_async_session, request_db)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(execute("run-good"))
        tasks.create_task(execute("run-bad"))
        try:
            async with asyncio.timeout(40):
                await ready["run-good"].wait()
                await ready["run-bad"].wait()
                await execute("run-good")  # A second delivery cannot claim the same run.
            async with sessions() as db:
                assert (await latest_completed_snapshot(db, "repo")).id == "snapshot"
                assert await db.scalar(select(func.count()).select_from(File)) == 1
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                path = "/api/v1/repositories/repo/versions/good/source"
                assert (await client.get(path, params={"file_path": "new.py"})).status_code == 404
                responses = await asyncio.wait_for(asyncio.gather(*(
                    client.post("/api/v1/repositories/repo/search", json={"query": "run", "mode": "exact"})
                    for _ in range(5)
                )), timeout=10)
                for response in responses:
                    assert response.status_code == 200, response.text
                    assert response.json()["version_id"] == "snapshot"
                    assert [item["file_path"] for item in response.json()["results"]] == ["main.py"]
        finally:
            proceed.set()

    async with sessions() as db:
        assert (await latest_completed_snapshot(db, "repo")).id == "good"
        assert (await db.get(AnalysisRun, "run-bad")).error_log == "injected publication failure"
        assert (await db.get(RepositoryVersion, "bad")).status == "FAILED"
        assert await db.scalar(select(func.count()).select_from(File).where(File.repository_version_id == "bad")) == 0
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for repo, version, file_path, expected in (
            ("repo", "snapshot", "main.py", 200),
            ("repo", "good", "new.py", 200),
            ("other", "good", "new.py", 404),
        ):
            path = f"/api/v1/repositories/{repo}/versions/{version}/source"
            assert (await client.get(path, params={"file_path": file_path})).status_code == expected
        detail = await client.get("/api/v1/repositories/repo")
        graph = await client.get("/api/v1/repositories/repo/graph")
        assert detail.status_code == graph.status_code == 200
        assert detail.json()["version_id"] == graph.json()["version_id"] == "good"
        assert detail.json()["total_symbols"] == graph.json()["total_nodes"] == 1
        assert graph.json()["nodes"][0]["file_path"] == "new.py"
        assert not graph.json()["truncated"]


async def _queued_ingestion(sessions, name, commit_sha=None):
    async with sessions.begin() as db:
        db.add(RepositoryVersion(id=name, repository_id="repo", branch="main", commit_hash=f"pending-{name}"))
        await db.flush()
        db.add(AnalysisRun(id=f"run-{name}", repository_version_id=name))
        await db.flush()
        await enqueue_job(db, analysis_run_id=f"run-{name}", commit_sha=commit_sha)


async def test_postgres_revision_two_upgrades_revision_one_jobs(postgres):
    engine, sessions = postgres
    await initialize_database(engine)
    await seed_evidence(sessions)
    async with engine.begin() as conn:
        await conn.exec_driver_sql("DROP TABLE background_jobs, queue_admission")
        await conn.exec_driver_sql("UPDATE repolens_schema_revisions SET revision=1")
    async with sessions.begin() as db:
        db.add(RepositoryVersion(id="legacy-draft", repository_id="repo", commit_hash="pending-legacy", branch="main"))
        await db.flush()
        db.add(AnalysisRun(id="legacy-ingest", repository_version_id="legacy-draft", status="IN_PROGRESS"))
        db.add(AuditRun(id="legacy-audit", repository_version_id="snapshot"))
    await initialize_database(engine)
    await initialize_database(engine)
    async with sessions() as db:
        for model, run_id in ((AnalysisRun, "legacy-ingest"), (AuditRun, "legacy-audit")):
            run = await db.get(model, run_id)
            assert run.status == run.current_step == "FAILED"
            assert "predates durable dispatch" in run.error_log
            assert run.started_at is not None and run.completed_at is not None
        assert (await db.get(RepositoryVersion, "legacy-draft")).status == "FAILED"
        assert (await latest_completed_snapshot(db, "repo")).id == "snapshot"
        assert (await db.get(FileContent, "file")).content
        assert await db.scalar(select(func.count()).select_from(BackgroundJob)) == 0


async def test_postgres_bounded_pool_times_out_and_recovers(postgres):
    engine, _ = postgres
    bounded = create_async_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=0.2)
    try:
        async with bounded.connect() as held:
            assert (await held.exec_driver_sql("SELECT 1")).scalar_one() == 1
            with pytest.raises(PoolTimeout):
                async with bounded.connect():
                    pytest.fail("The single occupied pool slot must prevent a second checkout")
        async with bounded.connect() as released:
            assert (await released.exec_driver_sql("SELECT 1")).scalar_one() == 1
        assert bounded.pool.checkedout() == 0
    finally:
        await bounded.dispose()


async def test_postgres_atomic_claim_skip_locked_and_reject_stale_worker(postgres):
    engine, sessions = postgres
    await initialize_database(engine)
    await seed_evidence(sessions)
    await _queued_ingestion(sessions, "first")
    await _queued_ingestion(sessions, "second")

    async def claim():
        async with sessions.begin() as db:
            return await claim_job(db, 60)

    async with sessions.begin() as lock:
        await lock.scalar(select(BackgroundJob.id).where(BackgroundJob.analysis_run_id == "run-first").with_for_update())
        other = await asyncio.wait_for(claim(), 5)
        assert other.analysis_run_id == "run-second"

    attempts = await asyncio.gather(*(claim() for _ in range(6)))
    first, = [attempt for attempt in attempts if attempt is not None]
    assert first.analysis_run_id == "run-first"
    async with sessions.begin() as db:
        await db.execute(update(BackgroundJob).where(BackgroundJob.id == first.id).values(available_at=0))
    recovered = await claim()
    assert recovered.id == first.id and recovered.token != first.token
    assert recovered.attempts == 2

    async with sessions.begin() as stale:
        with pytest.raises(LeaseLost):
            await first.fence(stale)
        assert not await first.renew(stale, 60)
    async with sessions.begin() as db:
        assert await recovered.renew(db, 60)
        assert (await db.get(AnalysisRun, "run-first")).status == "IN_PROGRESS"
        assert (await latest_completed_snapshot(db, "repo")).id == "snapshot"


async def test_postgres_concurrent_admissions_respect_shared_capacity(postgres, monkeypatch):
    engine, sessions = postgres
    await initialize_database(engine)
    monkeypatch.setenv("REPOLENS_QUEUE_CAPACITY", "2")

    async def request_db():
        async with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_async_session, request_db)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        responses = await asyncio.gather(*(
            client.post("/api/v1/repositories/ingest",
                        json={"github_url": f"https://github.com/burst/project-{index}", "commit_sha": "A" * 40})
            for index in range(20)
        ))
    assert sorted(response.status_code for response in responses) == [201] * 2 + [503] * 18
    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(RepositoryVersion)) == 2
        assert (await db.scalars(select(BackgroundJob.commit_sha))).all() == ["a" * 40] * 2


async def test_postgres_retries_rolled_back_publication_and_reaps_final_lease(postgres, tmp_path, monkeypatch):
    engine, sessions = postgres
    await initialize_database(engine)
    await seed_evidence(sessions)
    repo = tmp_path / "fixture"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "fresh.py").write_text("def fresh():\n    return 7\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=RepoLens", "-c", "user.email=tests@example.invalid",
                    "commit", "-m", "fixture"], cwd=repo, check=True, capture_output=True)
    async with sessions.begin() as db:
        (await db.get(Repository, "repo")).github_url = repo.as_uri()
    await _queued_ingestion(sessions, "retried")
    original = ingestion_worker.emit_progress
    first_publication = True

    async def inject_timeout(db, run, step, percent, details, **kwargs):
        nonlocal first_publication
        if step == "COMPLETED" and first_publication:
            first_publication = False
            await db.flush()
            async with sessions() as reader:
                assert (await latest_completed_snapshot(reader, "repo")).id == "snapshot"
                assert await reader.scalar(select(File.id).where(File.repository_version_id == "retried")) is None
            raise TimeoutError
        await original(db, run, step, percent, details, **kwargs)

    monkeypatch.setattr(ingestion_worker, "emit_progress", inject_timeout)
    assert await run_one_job(sessions, 60)
    async with sessions.begin() as db:
        job = await db.scalar(select(BackgroundJob))
        assert job.attempts == 1 and job.commit_sha
        assert job.claim_token is None and job.available_at > await db.scalar(select(queue_clock(db)))
        run = await db.get(AnalysisRun, "run-retried")
        assert run.status == "QUEUED" and "timed out" in run.error_log
        assert await db.scalar(select(File.id).where(File.repository_version_id == "retried")) is None
        job.available_at = 0
    assert sum(await asyncio.gather(*(run_one_job(sessions, 60) for _ in range(2)))) == 1
    async with sessions() as db:
        assert (await latest_completed_snapshot(db, "repo")).id == "retried"
        assert (await db.get(AnalysisRun, "run-retried")).error_log is None
        assert await db.scalar(select(func.count(File.id)).where(File.repository_version_id == "retried")) == 1
        assert await db.scalar(select(func.count(CodeChunk.id)).join(File).where(File.repository_version_id == "retried")) == 1
        assert await db.scalar(select(func.count()).select_from(BackgroundJob)) == 0

    monkeypatch.setenv("REPOLENS_JOB_MAX_ATTEMPTS", "1")
    await _queued_ingestion(sessions, "exhausted")
    async with sessions.begin() as db:
        abandoned = await claim_job(db, 60)
        await db.execute(update(BackgroundJob).where(BackgroundJob.id == abandoned.id).values(available_at=0))
    assert await run_one_job(sessions, 60)
    assert not await run_one_job(sessions, 60)
    async with sessions() as db:
        run = await db.get(AnalysisRun, "run-exhausted")
        assert run.status == "FAILED" and "lease expired" in run.error_log
        assert (await latest_completed_snapshot(db, "repo")).id == "retried"
