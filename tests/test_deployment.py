import asyncio

import pytest

from packages.db.session import database_url
from services.worker import runner


@pytest.mark.parametrize("url", [
    "sqlite+aiosqlite:///:memory:",
    "postgresql+asyncpg://postgres:temporary@db/repolens",
    "postgresql+asyncpg://repolens_app:replace-runtime-password@db/repolens",
    "postgresql+asyncpg://repolens_app@db/repolens",
    "malformed",
])
def test_production_rejects_invalid_database_credentials(monkeypatch, url):
    monkeypatch.setenv("REPOLENS_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(RuntimeError) as error:
        database_url()
    assert url not in str(error.value)


@pytest.mark.asyncio
async def test_worker_drains_attempt_before_stopping(monkeypatch):
    stop = asyncio.Event()
    claimed = asyncio.Event()
    finish = asyncio.Event()
    attempts = []

    async def run_claim(sessions, lease):
        attempts.append(lease)
        claimed.set()
        await finish.wait()
        return True

    monkeypatch.setattr(runner, "run_one_job", run_claim)
    async with asyncio.timeout(2):
        worker = asyncio.create_task(runner.run_workers(None, 1, 30, stop))
        await claimed.wait()
        stop.set()
        assert not worker.done()
        finish.set()
        await worker
    assert attempts == [30]
