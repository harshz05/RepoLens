"""Run durable ingestion and audit jobs in a process separate from FastAPI."""

import asyncio
import logging
from contextlib import suppress

from sqlalchemy.exc import OperationalError, SQLAlchemyError

from packages.code_intel.embeddings.provider import EmbeddingUnavailable
from packages.db.jobs import JobClaim, LeaseLost, claim_job, fail_job, job_setting
from packages.db.session import AsyncSessionLocal, engine, init_db
from services.worker.audit_worker import run_audit_pipeline
from services.worker.ingestion_worker import run_ingestion_pipeline

logger = logging.getLogger(__name__)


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
    try:
        if job.attempts > job.max_attempts:
            logger.info("Reaping job %s after its final lease expired", job.id)
            async with sessions.begin() as session:
                await fail_job(session, job, "Worker lease expired after the final attempt.", retryable=False)
        else:
            logger.info("Claimed job %s, attempt %s", job.id, job.attempts)
            async with sessions() as session:
                if job.analysis_run_id is not None:
                    await run_ingestion_pipeline(job.analysis_run_id, session, commit_sha=job.commit_sha, job=job)
                else:
                    await run_audit_pipeline(job.audit_run_id, session, job.enable_ai_review, job=job)
    except LeaseLost:
        logger.info("Stopped stale attempt for job %s", job.id)
    except Exception as exc:
        reason = "Job operation timed out" if isinstance(exc, TimeoutError) else str(exc) or type(exc).__name__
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
    return True


async def run_workers(sessions, concurrency: int, lease_seconds: int) -> None:
    async def slot():
        while True:
            try:
                if await run_one_job(sessions, lease_seconds):
                    continue
            except SQLAlchemyError as exc:
                # An unrecordable failure stays leased and can be recovered once the DB returns.
                logger.warning("Worker could not access the queue (%s)", type(exc).__name__)
            await asyncio.sleep(1)

    async with asyncio.TaskGroup() as tasks:
        for _ in range(concurrency):
            tasks.create_task(slot())


async def main() -> None:
    default_slots = 1 if engine.dialect.name == "sqlite" else 2
    concurrency = job_setting("REPOLENS_WORKER_CONCURRENCY", default_slots, 1, 8)
    lease_seconds = job_setting("REPOLENS_JOB_LEASE_SECONDS", 120, 6, 3600)
    await init_db()
    logger.info("Worker started with %s slots and %ss leases", concurrency, lease_seconds)
    try:
        await run_workers(AsyncSessionLocal, concurrency, lease_seconds)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
