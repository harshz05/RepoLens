from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from apps.api.app.main import app
from packages.db.models import AuditRun, File, QualityFinding, Repository, RepositoryVersion, SecurityFinding
from packages.db.session import AsyncSessionLocal, init_db


async def test_filters_apply_before_finding_pagination():
    await init_db()
    async with AsyncSessionLocal() as session:
        repo = Repository(owner=uuid4().hex, name="pagination", github_url="https://github.com/example/pagination")
        session.add(repo)
        await session.flush()
        version = RepositoryVersion(repository_id=repo.id, commit_hash="published", branch="main", status="COMPLETED")
        session.add(version)
        await session.flush()
        audit = AuditRun(repository_version_id=version.id, status="COMPLETED")
        target = File(repository_version_id=version.id, path="src/target.py", language="python",
                      line_count=1, byte_size=1, sha256_hash="hash")
        other = File(repository_version_id=version.id, path="src/decoy.py", language="python",
                     line_count=1, byte_size=1, sha256_hash="hash")
        session.add_all([audit, target, other])
        await session.flush()
        for index, file, severity in [(0, other, "CRITICAL"), (1, target, "LOW"), (2, target, "LOW")]:
            common = {
                "audit_run_id": audit.id, "file_id": file.id, "severity": severity,
                "start_line": 1, "end_line": 1, "detection_source": "STATIC_RULE",
                "title": "Example finding", "description": "Example", "confidence": 0.9,
            }
            session.add(SecurityFinding(
                **common, rule_id=f"SEC-TEST-{index}", category="Test", evidence="evidence", remediation="review",
            ))
            session.add(QualityFinding(
                **common, rule_id=f"QUAL-TEST-{index}", metric_name="count", value=10,
                threshold=5, recommendation="review",
            ))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        base = f"/api/v1/repositories/{repo.id}"
        for category in ("security", "quality"):
            params = {"audit_id": audit.id, "file_path": "target", "limit": 1}
            first = await client.get(f"{base}/{category}/findings", params=params)
            second = await client.get(f"{base}/{category}/findings", params={**params, "offset": 1})
            assert first.status_code == second.status_code == 200
            assert len(first.json()) == len(second.json()) == 1
            assert first.json()[0]["file_path"] == second.json()[0]["file_path"] == "src/target.py"
            assert first.json()[0]["id"] != second.json()[0]["id"]
            queried = await client.get(f"{base}/{category}/findings", params={**params, "q": "test-2"})
            assert queried.json()[0]["rule_id"].endswith("-2")
