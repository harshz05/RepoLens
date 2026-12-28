import asyncio
import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from packages.db.jobs import enqueue_job
from packages.db.models import AnalysisRun, AuditRun, BackgroundJob, File, Repository, RepositoryVersion
from packages.db.session import initialize_database
from services.worker import runner
from services.worker.ingestion_worker import emit_progress

ROOT = Path(__file__).resolve().parents[1]
REPOSITORIES = "/api/v1/repositories"


def git(repo, *arguments):
    return subprocess.check_output(
        ["git", "-c", "user.name=RepoLens", "-c", "user.email=tests@example.invalid", *arguments],
        cwd=repo, text=True,
    ).strip()


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


@contextmanager
def process(directory, name, env, *arguments):
    log = directory / f"{name}.log"
    with log.open("w", encoding="utf-8") as output:
        child = subprocess.Popen(
            [sys.executable, "-B", *arguments], cwd=ROOT, env=env, stdout=output, stderr=subprocess.STDOUT,
        )
        try:
            yield child
        except Exception as exc:
            exc.add_note(f"{name} output:\n{log.read_text(encoding='utf-8', errors='replace')}")
            raise
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=15)


async def wait_until(condition, child):
    async with asyncio.timeout(40):
        while not await condition():
            assert child.poll() is None, f"Child exited with {child.returncode}"
            await asyncio.sleep(0.1)


async def ready(client, child):
    async def health():
        try:
            return (await client.get("/", timeout=1)).is_success
        except httpx.RequestError:
            return False

    await wait_until(health, child)


async def progress(client, path, predicate):
    async with asyncio.timeout(45):
        async with client.stream("GET", path) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if line.startswith("data: "):
                    event = json.loads(line.removeprefix("data: "))
                    if predicate(event):
                        return event
    raise AssertionError("Progress stream closed before the expected event")


HOLD_PUBLICATION = """
import asyncio
import os
from pathlib import Path
from services.worker import ingestion_worker, runner

original = ingestion_worker.emit_progress

async def hold(session, run, step, percent, details, **kwargs):
    if step == "COMPLETED":
        await session.flush()
        Path(os.environ["REPOLENS_TEST_PUBLICATION"]).touch()
        await asyncio.Event().wait()
    await original(session, run, step, percent, details, **kwargs)

ingestion_worker.emit_progress = hold
asyncio.run(runner.main())
"""


async def test_queued_and_active_jobs_survive_api_and_worker_process_restarts(tmp_path):
    repo = tmp_path / "repository"
    repo.mkdir()
    git(repo, "init", "-b", "main")
    (repo / "example.py").write_text("def first():\n    return 1\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "first")
    original_commit = git(repo, "rev-parse", "HEAD")
    publication = tmp_path / "publication"
    checkout_dir = tmp_path / "checkouts"
    checkout_dir.mkdir()
    url = f"sqlite+aiosqlite:///{(tmp_path / 'durability.db').as_posix()}"
    env = {
        **os.environ, "DATABASE_URL": url, "GEMINI_API_KEY": "", "REPOLENS_WORKER_CONCURRENCY": "1",
        "REPOLENS_JOB_LEASE_SECONDS": "6", "REPOLENS_JOB_MAX_ATTEMPTS": "2", "REPOLENS_QUEUE_CAPACITY": "1",
        "REPOLENS_TEST_PUBLICATION": str(publication), "TMP": str(checkout_dir), "TEMP": str(checkout_dir),
        "TMPDIR": str(checkout_dir),
    }
    db_engine = create_async_engine(url)
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    try:
        await initialize_database(db_engine)
        async with sessions.begin() as db:
            db.add(Repository(id="project", owner="durability", name="project",
                              github_url="https://github.com/durability/project"))
            await db.flush()
            db.add(RepositoryVersion(id="old", repository_id="project", commit_hash="a" * 40,
                                     branch="main", status="COMPLETED"))

        def api_client(name):
            port = free_port()
            return (
                process(tmp_path, name, env, "-m", "uvicorn", "apps.api.app.main:app", "--port", str(port)),
                httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20),
            )

        api_a, client_a = api_client("api-a")
        payload = {"github_url": "https://github.com/durability/project"}
        with api_a as child:
            async with client_a as client:
                await ready(client, child)
                response = await client.post(f"{REPOSITORIES}/ingest", json=payload)
                assert response.status_code == 201, response.text
                run_id = response.json()["analysis_run_id"]
                version_id = response.json()["repository_version_id"]
                full = await client.post(f"{REPOSITORIES}/ingest", json=payload)
                assert full.status_code == 503 and full.headers["retry-after"] == "5"
        async with sessions.begin() as db:
            assert await db.scalar(select(func.count()).select_from(BackgroundJob)) == 1
            assert await db.scalar(select(func.count()).select_from(RepositoryVersion)) == 2
            # Keep the HTTP submission contract while the test worker clones real local Git.
            (await db.get(Repository, "project")).github_url = repo.as_uri()

        events = f"{REPOSITORIES}/events/{run_id}"
        api_b, client_b = api_client("api-b")
        with api_b as observer:
            async with client_b as client:
                await ready(client, observer)
                assert (await progress(client, events, lambda _: True))["step"] == "QUEUED"
                with process(tmp_path, "worker-a", env, "-c", HOLD_PUBLICATION) as worker:
                    async def staged():
                        return publication.exists()

                    await wait_until(staged, worker)
                    assert (await progress(client, events, lambda _: True))["step"] == "FINALIZING"
                    assert (await client.get(f"{REPOSITORIES}/project")).json()["version_id"] == "old"
                    async with sessions() as db:
                        assert await db.scalar(select(File.id).where(File.repository_version_id == version_id)) is None
                # The killed worker resolved the branch before publication. Make the branch move.
                (repo / "example.py").write_text("def later():\n    return 2\n", encoding="utf-8")
                git(repo, "commit", "-am", "branch moved")

        api_c, client_c = api_client("api-c")
        with api_c as observer:
            async with client_c as client:
                await ready(client, observer)
                assert (await progress(client, events, lambda _: True))["step"] == "FINALIZING"
                with process(tmp_path, "worker-b", env, "-m", "services.worker.runner") as worker:
                    await progress(client, events, lambda event: event["step"] == "COMPLETED")
                    assert worker.poll() is None
                    assert (await progress(client, events, lambda _: True))["step"] == "COMPLETED"
                    audit = await client.post(f"{REPOSITORIES}/project/audit", json={"enable_ai_review": True})
                    assert audit.status_code == 202, audit.text
                    audit_id = audit.json()["audit_run_id"]
                    await progress(client, f"{REPOSITORIES}/audit/events/{audit_id}",
                                   lambda event: event["step"] == "COMPLETED")

        async with sessions() as db:
            assert (await db.get(AnalysisRun, run_id)).status == "COMPLETED"
            assert (await db.get(RepositoryVersion, version_id)).commit_hash == original_commit
            assert await db.scalar(select(func.count()).select_from(BackgroundJob)) == 0
            assert await db.scalar(select(func.count(File.id)).where(File.repository_version_id == version_id)) == 1
            audit = await db.get(AuditRun, audit_id)
            assert json.loads(audit.summary_metrics_json)["ai_review_requested"] is True
    finally:
        await db_engine.dispose()


async def test_sqlite_worker_slots_bound_a_twenty_job_burst(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'burst.db').as_posix()}")
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    finished = asyncio.Event()
    two_slots_active = asyncio.Event()
    active = set()
    completed = set()
    peak = 0

    async def process_test_job(run_id, db, *, commit_sha, job):
        nonlocal peak
        assert run_id not in active and run_id not in completed
        active.add(run_id)
        peak = max(peak, len(active))
        if len(active) == 2:
            two_slots_active.set()
        await two_slots_active.wait()
        run = await db.get(AnalysisRun, run_id)
        run.status = "COMPLETED"
        await emit_progress(db, run, "COMPLETED", 100, "Processed test job", job=job)
        active.remove(run_id)
        completed.add(run_id)
        if len(completed) == 20:
            finished.set()

    monkeypatch.setattr(runner, "run_ingestion_pipeline", process_test_job)
    try:
        await initialize_database(engine)
        async with sessions.begin() as db:
            db.add(Repository(id="burst", owner="test", name="burst", github_url="https://github.com/test/burst"))
            await db.flush()
            for index in range(20):
                version = RepositoryVersion(repository_id="burst", commit_hash=f"pending-{index}", branch="main")
                db.add(version)
                await db.flush()
                run = AnalysisRun(repository_version_id=version.id)
                db.add(run)
                await db.flush()
                await enqueue_job(db, analysis_run_id=run.id)
        worker = asyncio.create_task(runner.run_workers(sessions, concurrency=2, lease_seconds=60))
        try:
            await asyncio.wait_for(finished.wait(), 20)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        assert peak == 2 and len(completed) == 20
        async with sessions() as db:
            assert await db.scalar(select(func.count()).select_from(BackgroundJob)) == 0
    finally:
        await engine.dispose()
