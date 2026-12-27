from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from packages.code_intel.git import COMMIT_SHA, GitError
from packages.code_intel.impact.analysis import build_report, snapshot_ref
from packages.code_intel.impact.explanation import explain_report
from packages.code_intel.impact.schemas import (
    ExplainImpactRequest, ExplainImpactResponse, ImpactReportSchema, ImpactRequest, SnapshotRef,
)
from packages.db.models import ImpactReport, Repository, RepositoryVersion, generate_uuid_str
from packages.db.session import get_async_session
from services.worker.ingestion_worker import validate_github_url

router = APIRouter(prefix="/repositories", tags=["Change impact"])
ALGORITHM_VERSION = 3


@router.get("/{repository_id}/impact/snapshots", response_model=list[SnapshotRef])
async def list_impact_snapshots(
    repository_id: str,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    if await db.get(Repository, repository_id) is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    versions = await db.scalars(
        select(RepositoryVersion)
        .where(RepositoryVersion.repository_id == repository_id, RepositoryVersion.status == "COMPLETED")
        .order_by(RepositoryVersion.processed_at.desc().nulls_last(), RepositoryVersion.id)
        .offset(offset).limit(limit)
    )
    return [snapshot_ref(version) for version in versions if COMMIT_SHA.fullmatch(version.commit_hash)]


@router.post("/{repository_id}/impact", response_model=ImpactReportSchema)
async def compare_snapshots(repository_id: str, request: ImpactRequest,
                            db: AsyncSession = Depends(get_async_session)):
    repository = await db.get(Repository, repository_id)
    if repository is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    versions = await db.scalars(
        select(RepositoryVersion).where(
            RepositoryVersion.repository_id == repository_id, RepositoryVersion.status == "COMPLETED",
            RepositoryVersion.id.in_([request.base_version_id, request.target_version_id]),
        )
    )
    by_id = {version.id: version for version in versions}
    base, target = by_id.get(request.base_version_id), by_id.get(request.target_version_id)
    if base is None or target is None:
        raise HTTPException(status_code=404, detail="Completed snapshots not found in this repository")
    if not COMMIT_SHA.fullmatch(base.commit_hash) or not COMMIT_SHA.fullmatch(target.commit_hash):
        raise HTTPException(status_code=409, detail="Index both commits again to obtain full Git commit IDs")
    cached = select(ImpactReport).where(
        ImpactReport.repository_id == repository_id, ImpactReport.base_version_id == base.id,
        ImpactReport.target_version_id == target.id, ImpactReport.algorithm_version == ALGORITHM_VERSION,
    )
    report = await db.scalar(cached)
    if report is not None:
        return ImpactReportSchema.model_validate_json(report.report_json)
    if not validate_github_url(repository.github_url):
        raise HTTPException(status_code=409, detail="This repository has no supported Git remote")

    # Release the database connection before fetching Git objects.
    remote = repository.github_url
    await db.commit()
    try:
        result = await build_report(db, generate_uuid_str(), remote, base, target)
    except TimeoutError as error:
        raise HTTPException(status_code=504, detail="Git comparison timed out") from error
    except GitError as error:
        raise HTTPException(status_code=502, detail="Could not compare the Git objects from this remote") from error

    db.add(ImpactReport(
        id=result.id, repository_id=repository_id, base_version_id=base.id, target_version_id=target.id,
        algorithm_version=ALGORITHM_VERSION, report_json=result.model_dump_json(),
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        report = await db.scalar(cached)
        if report is None:
            raise
        return ImpactReportSchema.model_validate_json(report.report_json)
    return result


@router.post("/{repository_id}/impact/{report_id}/explain", response_model=ExplainImpactResponse)
async def explain_impact(repository_id: str, report_id: str, request: ExplainImpactRequest,
                         db: AsyncSession = Depends(get_async_session)):
    report = await db.scalar(
        select(ImpactReport).where(ImpactReport.id == report_id, ImpactReport.repository_id == repository_id)
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Impact report not found in this repository")
    result = ImpactReportSchema.model_validate_json(report.report_json)
    if request.symbol_id and not any(item.symbol.id == request.symbol_id for item in result.impacts):
        raise HTTPException(status_code=404, detail="Affected symbol not found in this report")
    return await explain_report(db, repository_id, result, request)
