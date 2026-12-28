from sqlalchemy import Connection, func, select, update

from packages.db.models import AnalysisRun, AuditRun, BackgroundJob, QueueAdmission, RepositoryVersion


def initialize_job_queue(connection: Connection) -> None:
    """Initialize once, after old API/worker processes have been stopped."""
    BackgroundJob.__table__.create(connection, checkfirst=True)
    QueueAdmission.__table__.create(connection, checkfirst=True)
    if connection.scalar(select(QueueAdmission.id).where(QueueAdmission.id == 1)) is not None:
        return

    connection.execute(QueueAdmission.__table__.insert().values(id=1))
    active = ("QUEUED", "IN_PROGRESS")
    connection.execute(
        update(RepositoryVersion)
        .where(
            RepositoryVersion.status.in_(("PENDING", "IN_PROGRESS")),
            RepositoryVersion.id.in_(
                select(AnalysisRun.repository_version_id).where(AnalysisRun.status.in_(active))
            ),
        )
        .values(status="FAILED")
    )
    message = "This run predates durable dispatch. Submit a new run to recover its inputs."
    for model in (AnalysisRun, AuditRun):
        connection.execute(
            update(model)
            .where(model.status.in_(active))
            .values(status="FAILED", current_step="FAILED", progress_percentage=0.0,
                    step_details=message, error_log=message,
                    started_at=func.coalesce(model.started_at, func.now()), completed_at=func.now())
        )
