# RepoLens Development Guide

Welcome to the **RepoLens** developer guide. This document outlines setup instructions, environment configurations, and testing workflows for Milestone 1.

---

## 1. Prerequisites

- **Python:** 3.12+
- **Node.js:** 20+ / 22+
- **Git:** Installed and available on system PATH.
- **Docker & Docker Compose (optional):** PostgreSQL 16 with pgvector. The Compose Redis service is unused by RepoLens jobs.

---

## 2. Environment Setup

1. Copy `.env.example` to `.env`:
   ```bash
   cp .env.example .env
   ```

2. Configuration variables:
   - `DATABASE_URL`: `sqlite+aiosqlite:///./repolens_dev.db` (Local SQLite dev engine) or `postgresql+asyncpg://postgres:postgres@localhost:5432/repolens` (Production PostgreSQL 16).
   - `NEXT_PUBLIC_API_URL`: `http://localhost:8000`

---

## 3. Running Backend Services

Install Python dependencies and launch the FastAPI gateway server:

```bash
pip install -r requirements.txt
python -m uvicorn apps.api.app.main:app --reload --port 8000
```

Start the worker from the repository root in a separate terminal:

```bash
python -m services.worker.runner
```

Set the same `DATABASE_URL` for both processes. With SQLite, use the same file via an absolute path or run both from the repository root. A memory-only SQLite URL cannot share work between processes. Export Python service environment variables in both terminals or configure the process launcher to load them. The root `npm run dev` script starts the API, worker, and web app together.

The queue admits 100 active jobs by default and returns HTTP 503 with a retry hint when full. `REPOLENS_JOB_MAX_ATTEMPTS` defaults to three. `REPOLENS_JOB_LEASE_SECONDS` defaults to 120. `REPOLENS_WORKER_CONCURRENCY` defaults to one slot per SQLite worker process or two per PostgreSQL worker process. Stop old API and worker processes before upgrading from Batch 2. The migration preserves completed evidence and fails legacy unfinished runs whose callback inputs cannot be recovered. Resubmit those runs after restarting both services.

---

## 4. Running Frontend Web App

Install Node dependencies and launch Next.js 15 App Router:

```bash
cd apps/web
npm install
npm run dev
```

Open your browser at `http://localhost:3000`.

---

## 5. Running Automated Tests

Run backend unit and integration test suites:

```bash
pytest tests/
```

Some tests build a throwaway local git repository, so `git` must be installed and `user.name` / `user.email` configured (CI sets these automatically).

Run the browser regressions from `apps/web`. The tests start the production build and mock the API in the browser, so they run without FastAPI or Gemini.

```bash
npx playwright install chromium
npm run build
npm run test:e2e
```

Set `PLAYWRIGHT_CHANNEL=chrome` in your shell to use an installed Chrome browser.

### Live M4 release smoke

The live suite starts FastAPI, the independent worker, and the production Next.js server. It clones public Flask and Ky repositories and uses local embeddings. Have ports 8000 and 3100 available, and use a fresh database path for each run. Run these PowerShell commands from `apps/web`.

```powershell
$env:NEXT_PUBLIC_API_URL = "http://localhost:8000"
npm run build
$smokeDatabase = Join-Path ([System.IO.Path]::GetTempPath()) ("repolens-m4-" + [guid]::NewGuid().ToString("N") + ".db")
$env:REPOLENS_SMOKE_DB = "sqlite+aiosqlite:///" + $smokeDatabase.Replace('\', '/')
$env:PLAYWRIGHT_CHANNEL = "chrome"
npx playwright test --config playwright.live.config.ts m4-release.live.ts --reporter=list
```

Leave `PLAYWRIGHT_CHANNEL` unset to use the Playwright-installed Chromium. GitHub network access is required for shallow clones. Results and failure traces are written under `apps/web/.next/playwright-live`.

### Live M5 change-impact smoke

Use the same setup with a fresh temporary database. Run `npx playwright test --config playwright.live.config.ts m5-impact.live.ts --reporter=list` to ingest two pinned commits each from Flask and Ky, compare both pairs, render their recorded impact paths, and open an exact source citation from impact chat. The test records cold comparison and cached response timings. Remove only the temporary database created for the run after Playwright has stopped the servers and worker.

## 6. Configuration Notes

- `CORS_ORIGINS` — comma-separated list of allowed frontend origins (default `http://localhost:3000,http://127.0.0.1:3000`). Add your deployed frontend URL here.
- **Upgrading an existing dev database:** the audit pipeline needs stored source (`file_contents`) and symbol metadata. SQLite dev DBs gain the new column automatically, but repositories ingested earlier must be **re-ingested** before they can be audited. Deleting `repolens_dev.db` is the simplest reset.
- **Windows:** git may check files out with CRLF line endings; the tests normalise newlines, and stored source keeps the original bytes.

## 7. Continuous Integration

`.github/workflows/ci.yml` runs the SQLite backend suite, PostgreSQL 16 integration suite, frontend production build, TypeScript check, and Chromium regressions on pushes to `main` and `m6/**` and on pull requests.

---
*End of Development Guide*
