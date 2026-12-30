import pytest
import pytest_asyncio
from httpx import AsyncClient, ASGITransport
from packages.db.session import init_db
from apps.api.app.main import app

@pytest_asyncio.fixture(autouse=True)
async def setup_database():
    await init_db()

@pytest.mark.asyncio
async def test_root_endpoint():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"

@pytest.mark.asyncio
async def test_invalid_repo_url_ingest():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/repositories/ingest", json={"github_url": "invalid-url"})
        assert response.status_code == 400
        assert "Invalid repository URL" in response.json()["detail"]

@pytest.mark.asyncio
async def test_list_repositories():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/api/v1/repositories")
        assert response.status_code == 200
        assert isinstance(response.json(), list)

@pytest.mark.asyncio
async def test_cors_rejects_unlisted_origin():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        bad = await client.get("/", headers={"Origin": "https://evil.example"})
        assert "access-control-allow-origin" not in bad.headers
        ok = await client.get("/", headers={"Origin": "http://localhost:3000"})
        assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"


@pytest.mark.asyncio
async def test_readiness_distinguishes_database_failure_from_liveness(monkeypatch):
    async def unavailable():
        raise RuntimeError("private connection details")

    monkeypatch.setattr("apps.api.app.main.check_database", unavailable)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health/live")).json() == {"status": "alive", "scope": "api_process"}
        response = await client.get("/health/ready")
        assert response.status_code == 503
        assert response.json() == {"status": "unavailable", "scope": "api_database"}
        assert len(response.headers["X-Request-ID"]) == 32
        assert (await client.get("/")).status_code == 503
