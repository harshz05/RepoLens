from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from apps.api.app.main import app
from packages.db.models import File, FileContent, Repository, RepositoryVersion
from packages.db.session import AsyncSessionLocal, init_db


async def test_source_uses_the_exact_completed_snapshot_path_and_line_range():
    await init_db()
    async with AsyncSessionLocal() as session:
        repo, other = [
            Repository(owner=uuid4().hex, name=name, github_url=f"https://github.com/example/{name}")
            for name in ("first", "other")
        ]
        session.add_all([repo, other])
        await session.flush()
        history, newest, draft = [
            RepositoryVersion(repository_id=repo.id, commit_hash=commit, branch="main", status=status)
            for commit, status in (("old", "COMPLETED"), ("new", "COMPLETED"), ("draft", "IN_PROGRESS"))
        ]
        session.add_all([history, newest, draft])
        await session.flush()
        files = [
            File(repository_version_id=version.id, path="src/with space.py", language="python",
                 line_count=4, byte_size=20, sha256_hash="hash")
            for version in (history, newest, draft)
        ]
        session.add_all(files)
        await session.flush()
        session.add_all([
            FileContent(file_id=file.id, content=content)
            for file, content in zip(files[:2], ["first\r\n\r\n  old line\rfinal", "new line\n"], strict=True)
        ])
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/v1/repositories/{repo.id}/versions"
        path = {"file_path": "src/with space.py"}
        response = await client.get(f"{base}/{history.id}/source", params={**path, "start_line": 2, "limit": 2})
        assert response.status_code == 200
        assert response.json() == {
            "version_id": history.id, "commit_hash": "old", "file_path": path["file_path"],
            "start_line": 2, "total_lines": 4, "lines": ["", "  old line"],
        }
        assert (await client.get(f"{base}/{history.id}/source", params={**path, "start_line": 5})).status_code == 416
        assert (await client.get(f"{base}/{draft.id}/source", params=path)).status_code == 404
        assert (await client.get(f"{base}/{history.id}/source", params={"file_path": "with space.py"})).status_code == 404
        assert (await client.get(
            f"/api/v1/repositories/{other.id}/versions/{history.id}/source", params=path,
        )).status_code == 404
