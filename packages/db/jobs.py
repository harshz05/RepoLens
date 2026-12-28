import os
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import case, delete, extract, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import raiseload

from packages.db.models import AnalysisRun, AuditRun, BackgroundJob, QueueAdmission, RepositoryVersion, generate_uuid_str


class QueueFull(RuntimeError):
    pass


class LeaseLost(RuntimeError):
    pass


def job_setting(name: str, default: int, minimum: int, maximum: int) -> int:
    value = int(os.getenv(name, default))
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def queue_clock(session: AsyncSession):
    if session.get_bind().dialect.name == "postgresql":
        return extract("epoch", func.clock_timestamp())
    return extract("epoch", func.current_timestamp())


async def reserve_queue_capacity(session: AsyncSession) -> None:
    # Serialize admissions, with no lock held during job execution.
    lock = await session.execute(update(QueueAdmission).where(QueueAdmission.id == 1).values(id=1))
    if lock.rowcount != 1:
        raise RuntimeError("Durable job queue was not initialized")
    limit = job_setting("REPOLENS_QUEUE_CAPACITY", 100, 1, 10_000)
    if await session.scalar(select(func.count()).select_from(BackgroundJob)) >= limit:
        raise QueueFull


async def enqueue_job(
    session: AsyncSession, *, analysis_run_id: str | None = None, audit_run_id: str | None = None,
    commit_sha: str | None = None, enable_ai_review: bool = False,
) -> None:
    session.add(BackgroundJob(
        analysis_run_id=analysis_run_id, audit_run_id=audit_run_id,
        commit_sha=commit_sha, enable_ai_review=enable_ai_review,
        available_at=await session.scalar(select(queue_clock(session))),
        max_attempts=job_setting("REPOLENS_JOB_MAX_ATTEMPTS", 3, 1, 10),
    ))


@dataclass(frozen=True)
class JobClaim:
    id: str
    token: str
    analysis_run_id: str | None
    audit_run_id: str | None
    commit_sha: str | None
    enable_ai_review: bool
    attempts: int
    max_attempts: int

    def owned(self):
        return (BackgroundJob.id == self.id, BackgroundJob.claim_token == self.token)

    async def fence(self, session: AsyncSession) -> None:
        if not await self.renew(session, 0):
            raise LeaseLost(f"Job {self.id} no longer owns its lease")

    async def renew(self, session: AsyncSession, seconds: int) -> bool:
        clock = queue_clock(session)
        result = await session.execute(
            update(BackgroundJob)
            .where(*self.owned(), BackgroundJob.available_at > clock)
            .values(available_at=clock + seconds if seconds else BackgroundJob.available_at)
        )
        return result.rowcount == 1

    async def finish(self, session: AsyncSession) -> None:
        # The caller has already fenced and holds the queue row through commit.
        result = await session.execute(delete(BackgroundJob).where(*self.owned()))
        if result.rowcount != 1:
            raise LeaseLost(f"Job {self.id} no longer owns its lease")

    async def pin_commit(self, session: AsyncSession, sha: str) -> None:
        # Called while fenced in the same transaction as the next persisted progress update.
        await session.execute(update(BackgroundJob).where(*self.owned()).values(commit_sha=sha))


async def claim_job(session: AsyncSession, lease_seconds: int) -> JobClaim | None:
    clock = queue_clock(session)
    due = BackgroundJob.available_at <= clock
    candidate = select(BackgroundJob.id).where(due).order_by(BackgroundJob.available_at, BackgroundJob.id).limit(1)
    if session.get_bind().dialect.name == "postgresql":
        candidate = candidate.with_for_update(skip_locked=True)
    token = generate_uuid_str()
    # The extra value marks reclamation for terminal cleanup and never runs another attempt.
    attempts = case(
        (BackgroundJob.attempts < BackgroundJob.max_attempts, BackgroundJob.attempts + 1),
        else_=BackgroundJob.max_attempts + 1,
    )
    row = (await session.scalars(
        update(BackgroundJob)
        .where(BackgroundJob.id == candidate.scalar_subquery(), due)
        .values(claim_token=token, available_at=clock + lease_seconds, attempts=attempts)
        .returning(BackgroundJob)
        .execution_options(synchronize_session=False)
    )).one_or_none()
    if row is None:
        return None

    job = JobClaim(row.id, token, row.analysis_run_id, row.audit_run_id, row.commit_sha, row.enable_ai_review,
                   row.attempts, row.max_attempts)
    if job.attempts <= job.max_attempts:
        run, version = await _run_and_draft(session, job)
        run.status = "IN_PROGRESS"
        run.current_step = "STARTING"
        run.progress_percentage = 0.0
        run.step_details = f"Worker started attempt {job.attempts} of {job.max_attempts}."
        run.started_at = run.started_at or datetime.now(timezone.utc)
        if version is not None:
            version.status = "IN_PROGRESS"
    return job


async def _run_and_draft(session: AsyncSession, job: JobClaim):
    if job.analysis_run_id is not None:
        run = await session.get(AnalysisRun, job.analysis_run_id)
        return run, await session.get(RepositoryVersion, run.repository_version_id)
    return await session.get(AuditRun, job.audit_run_id, options=[raiseload("*")]), None


async def fail_job(session: AsyncSession, job: JobClaim, reason: str, *, retryable: bool) -> None:
    await job.fence(session)
    run, version = await _run_and_draft(session, job)
    run.error_log = reason[:2000]
    run.progress_percentage = 0.0
    if retryable and job.attempts < job.max_attempts:
        delay = min(2 ** job.attempts, 30)
        run.status = run.current_step = "QUEUED"
        run.step_details = f"Retry scheduled in {delay}s after attempt {job.attempts}: {run.error_log[:500]}"
        if version is not None:
            version.status = "PENDING"
        await session.execute(
            update(BackgroundJob).where(*job.owned())
            .values(claim_token=None, available_at=queue_clock(session) + delay)
        )
        return
    run.status = run.current_step = "FAILED"
    run.step_details = f"Error: {run.error_log[:500]}"
    run.completed_at = datetime.now(timezone.utc)
    if version is not None:
        version.status = "FAILED"
    await job.finish(session)
