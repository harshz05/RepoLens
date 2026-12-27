from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.models import RepositoryVersion


async def latest_completed_snapshot(
    session: AsyncSession, repository_id: str
) -> RepositoryVersion | None:
    statement = (
        select(RepositoryVersion)
        .where(
            RepositoryVersion.repository_id == repository_id,
            RepositoryVersion.status == "COMPLETED",
        )
        .order_by(RepositoryVersion.processed_at.desc().nulls_last(), RepositoryVersion.id)
        .limit(1)
    )
    return await session.scalar(statement)
