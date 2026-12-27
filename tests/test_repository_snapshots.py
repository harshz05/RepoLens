from datetime import datetime, timezone
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from apps.api.app.main import app
from apps.api.app.api.v1 import repositories
from packages.db.models import (
    AnalysisRun,
    AuditRun,
    ChatMessage,
    ChatSession,
    File,
    Repository,
    RepositoryVersion,
    Symbol,
)
from packages.db.session import AsyncSessionLocal, init_db


async def test_ingest_submissions_get_independent_drafts(monkeypatch):
    await init_db()

    async def leave_queued(*_):
        pass

    monkeypatch.setattr(repositories, "run_ingestion_pipeline", leave_queued)
    repository_url = f"https://github.com/{uuid4().hex}/repo"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.post("/api/v1/repositories/ingest", json={"github_url": repository_url})
        second = await client.post("/api/v1/repositories/ingest", json={"github_url": repository_url})
    assert first.status_code == second.status_code == 201
    left, right = first.json(), second.json()
    assert left["repository_id"] == right["repository_id"]
    assert left["repository_version_id"] != right["repository_version_id"]
    assert left["analysis_run_id"] != right["analysis_run_id"]


async def test_repository_views_use_completed_snapshots():
    await init_db()
    now = datetime.now(timezone.utc)
    async with AsyncSessionLocal() as session:
        repo = Repository(github_url="https://github.com/test/snapshots", owner=uuid4().hex, name="snapshots")
        pending_repo = Repository(github_url="https://github.com/test/pending", owner=uuid4().hex, name="pending")
        session.add_all([repo, pending_repo])
        await session.flush()

        completed = RepositoryVersion(repository_id=repo.id, commit_hash="published", branch="main", status="COMPLETED")
        failed = RepositoryVersion(repository_id=repo.id, commit_hash="failed", branch="main", status="FAILED", processed_at=now)
        pending = RepositoryVersion(repository_id=pending_repo.id, commit_hash="pending", branch="main", status="IN_PROGRESS")
        session.add_all([completed, failed, pending])
        await session.flush()
        session.add_all([
            File(repository_version_id=version.id, path=path, language="python",
                 line_count=1, byte_size=1, sha256_hash="hash")
            for version, path in [(completed, "published.py"), (failed, "failed.py"), (pending, "partial.py")]
        ])
        session.add_all([
            AnalysisRun(repository_version_id=failed.id, status="FAILED", started_at=now),
            AnalysisRun(repository_version_id=pending.id, status="IN_PROGRESS", started_at=now),
            AuditRun(repository_version_id=completed.id, status="COMPLETED"),
        ])
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        base = "/api/v1/repositories"
        detail = (await client.get(f"{base}/{repo.id}")).json()
        assert [file["path"] for file in detail["files"]] == ["published.py"]
        assert detail["latest_analysis_run"]["status"] == "FAILED"
        assert (await client.get(f"{base}/{repo.id}/graph")).json()["version_id"] == completed.id
        assert (await client.get(f"{base}/{repo.id}/audit/latest")).json()["version_id"] == completed.id

        pending_detail = (await client.get(f"{base}/{pending_repo.id}")).json()
        assert pending_detail["files"] == []
        assert pending_detail["latest_analysis_run"]["status"] == "IN_PROGRESS"
        summaries = {item["id"]: item for item in (await client.get(base)).json()}
        assert summaries[pending_repo.id]["latest_status"] == "IN_PROGRESS"
        assert summaries[pending_repo.id]["total_files"] == 0
        assert (await client.post(f"{base}/{pending_repo.id}/audit", json={"enable_ai_review": False})).status_code == 400
        assert (await client.post(f"{base}/{pending_repo.id}/reindex")).status_code == 400


async def test_nested_resources_are_scoped_to_the_repository():
    await init_db()
    async with AsyncSessionLocal() as session:
        first = Repository(github_url="https://github.com/test/first", owner=uuid4().hex, name="first")
        second = Repository(github_url="https://github.com/test/second", owner=uuid4().hex, name="second")
        session.add_all([first, second])
        await session.flush()
        first_version = RepositoryVersion(repository_id=first.id, commit_hash="first", branch="main", status="COMPLETED")
        second_version = RepositoryVersion(repository_id=second.id, commit_hash="second", branch="main", status="COMPLETED")
        session.add_all([first_version, second_version])
        await session.flush()
        file = File(repository_version_id=first_version.id, path="source.py", language="python",
                    line_count=1, byte_size=1, sha256_hash="hash")
        audit = AuditRun(repository_version_id=first_version.id, status="COMPLETED")
        chat = ChatSession(repository_id=first.id)
        session.add_all([file, audit, chat])
        await session.flush()
        symbol = Symbol(file_id=file.id, name="source", fully_qualified_name="source.py::source",
                        kind="function", start_line=1, end_line=1, start_col=0, end_col=1)
        session.add(symbol)
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for path in (
            f"symbols/{symbol.id}/dependencies",
            f"audit/{audit.id}",
            f"security/findings?audit_id={audit.id}",
            f"quality/findings?audit_id={audit.id}",
        ):
            assert (await client.get(f"/api/v1/repositories/{first.id}/{path}")).status_code == 200
            assert (await client.get(f"/api/v1/repositories/{second.id}/{path}")).status_code == 404

        request = {"message": "Where is the entry point?", "session_id": chat.id}
        assert (await client.post(f"/api/v1/repositories/{second.id}/chat", json=request)).status_code == 404
        response = await client.post(f"/api/v1/repositories/{first.id}/chat", json=request)
        assert response.status_code == 200
        assert response.json()["session_id"] == chat.id

    async with AsyncSessionLocal() as session:
        count = await session.scalar(
            select(func.count(ChatMessage.id)).where(ChatMessage.chat_session_id == chat.id)
        )
        assert count == 2
