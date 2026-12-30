"""Run durable ingestion and audit jobs in a process separate from FastAPI."""

import asyncio
import json
import logging
import signal
import sys
from contextlib import suppress
from pathlib import Path
from time import monotonic, perf_counter

from sqlalchemy.exc import OperationalError, SQLAlchemyError

from packages.code_intel.embeddings.provider import EmbeddingUnavailable, get_embedding_provider
from packages.code_intel.file_filter import RepositoryBudgetExceeded
from packages.code_intel.git import GitError
from packages.db.jobs import JobClaim, LeaseLost, claim_job, fail_job, job_setting
from packages.db.session import AsyncSessionLocal, check_database, engine, production, start_runtime
from services.worker.audit_worker import run_audit_pipeline
from services.worker.ingestion_worker import run_ingestion_pipeline

logger = logging.getLogger(__name__)
READY_FILE = Path("/tmp/repolens-worker-ready")


def job_log(event: str, job: JobClaim, **fields) -> None:
    logger.info(json.dumps({
        "event": event, "job_id": job.id, "attempt": job.attempts,
        "analysis_run_id": job.analysis_run_id, "audit_run_id": job.audit_run_id, **fields,
    }))


async def update_readiness() -> None:
    while True:
        try:
            await check_database()
            READY_FILE.write_text(str(monotonic()), encoding="ascii")
        except Exception:
            READY_FILE.unlink(missing_ok=True)
        await asyncio.sleep(5)


def worker_is_ready() -> bool:
    try:
        return 0 <= monotonic() - float(READY_FILE.read_text(encoding="ascii")) < 15
    except (OSError, ValueError):
        return False


async def _heartbeat(sessions, job: JobClaim, lease_seconds: int) -> None:
    while True:
        await asyncio.sleep(lease_seconds / 3)
        try:
            async with sessions.begin() as session:
                if not await job.renew(session, lease_seconds):
                    return
        except SQLAlchemyError:
            logger.warning("Could not renew job %s lease", job.id)


async def run_one_job(sessions, lease_seconds: int) -> bool:
    async with sessions.begin() as session:
        job = await claim_job(session, lease_seconds)
    if job is None:
        return False

    heartbeat = asyncio.create_task(_heartbeat(sessions, job, lease_seconds))
    started = perf_counter()
    outcome = "completed"
    try:
        if job.attempts > job.max_attempts:
            outcome = "expired"
            logger.info("Reaping job %s after its final lease expired", job.id)
            async with sessions.begin() as session:
                await fail_job(session, job, "Worker lease expired after the final attempt.", retryable=False)
        else:
            job_log("job_claimed", job)
            async with sessions() as session:
                if job.analysis_run_id is not None:
                    await run_ingestion_pipeline(job.analysis_run_id, session, commit_sha=job.commit_sha, job=job)
                else:
                    await run_audit_pipeline(job.audit_run_id, session, job.enable_ai_review, job=job)
    except LeaseLost:
        outcome = "lease_lost"
        logger.info("Stopped stale attempt for job %s", job.id)
    except Exception as exc:
        outcome = "failed"
        reason = "Job operation timed out" if isinstance(exc, TimeoutError) else f"Job failed ({type(exc).__name__})"
        if isinstance(exc, (GitError, RepositoryBudgetExceeded, EmbeddingUnavailable)):
            reason = str(exc)
        if isinstance(exc, SQLAlchemyError):
            # SQLAlchemy errors can contain indexed source and query parameters.
            reason = f"Database operation failed ({type(exc).__name__})"
        retryable = isinstance(exc, (TimeoutError, OperationalError, EmbeddingUnavailable))
        logger.warning("Job %s attempt %s failed (%s)", job.id, job.attempts, type(exc).__name__)
        try:
            async with sessions.begin() as session:
                await fail_job(session, job, reason, retryable=retryable)
        except LeaseLost:
            logger.info("Failure ignored for stale job %s", job.id)
    finally:
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat
        job_log("job_attempt_finished", job, outcome=outcome, duration_ms=round((perf_counter() - started) * 1000, 1))
    return True


async def run_workers(sessions, concurrency: int, lease_seconds: int, stop: asyncio.Event | None = None) -> None:
    stop = stop if stop is not None else asyncio.Event()

    async def slot():
        while not stop.is_set():
            try:
                if await run_one_job(sessions, lease_seconds):
                    continue
            except SQLAlchemyError as exc:
                # An unrecordable failure stays leased and can be recovered once the DB returns.
                logger.warning("Worker could not access the queue (%s)", type(exc).__name__)
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1)

    async with asyncio.TaskGroup() as tasks:
        for _ in range(concurrency):
            tasks.create_task(slot())


async def main() -> None:
    if production():
        get_embedding_provider()
    default_slots = 1 if engine.dialect.name == "sqlite" else 2
    concurrency = job_setting("REPOLENS_WORKER_CONCURRENCY", default_slots, 1, 8)
    lease_seconds = job_setting("REPOLENS_JOB_LEASE_SECONDS", 120, 6, 3600)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(signum, stop.set)
    await start_runtime()
    probe = asyncio.create_task(update_readiness()) if sys.platform != "win32" else None
    logger.info("Worker started with %s slots and %ss leases", concurrency, lease_seconds)
    try:
        await run_workers(AsyncSessionLocal, concurrency, lease_seconds, stop)
    finally:
        if probe is not None:
            probe.cancel()
            with suppress(asyncio.CancelledError):
                await probe
            READY_FILE.unlink(missing_ok=True)
        await engine.dispose()


if __name__ == "__main__":
    if sys.argv[1:] == ["--health"]:
        raise SystemExit(0 if worker_is_ready() else 1)
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
