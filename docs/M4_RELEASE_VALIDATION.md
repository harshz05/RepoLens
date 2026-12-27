# M4 release validation

## Result

The local SQLite release workflow passed with a real browser, FastAPI, Git, and the ingestion and audit workers. The first hosted run passed frontend checks and exposed a missing backend dependency in clean installations. Live PostgreSQL validation remains open. M5 work has not started.

The implementation baseline was local commit `f63d4bf`, following `9a5ac76`, `c0dfeee`, and `0e14391`. The release checks found a graph viewport bug and were repeated against a fresh build containing the fix.

## Live browser workflow

| Public repository and commit | Indexed and scanned | Graph | Audit output |
| --- | --- | --- | --- |
| Python · `pallets/flask` · `49943b5a94413a530761350f04e896f76e8d620e` | 224 of 224 indexed files scanned, 80 parsed for AST analysis | 1,622 nodes and 1,202 edges | 4 security findings and 888 quality findings |
| TypeScript · `sindresorhus/ky` · `1feef4d0774c3704a5bf1e36f3c9f4e10367b72a` | 114 of 114 indexed files scanned, 99 parsed for AST analysis | 1,015 nodes and 355 edges | 23 security findings and 852 quality findings |

Both smoke tests submitted ingestion in the workspace, observed terminal progress in the browser and from the persisted SSE endpoint, verified publication of the requested snapshot and a resolved cross-file call, and opened exact lines from the graph and a quality finding. The audits reported zero missing source files, Tree-sitter syntax errors, and rule failures. Counts reflect detector output and were not manually classified as confirmed vulnerabilities.

The third live scenario requested a nonexistent branch on Ky. It received a failed ingestion event, saw that the previous snapshot was still served, and successfully re-indexed the same commit. The old and new snapshots returned the same indexed source line independently.

The first Flask browser run timed out. A separate Chrome check confirmed that filtering had moved the selected node outside the old viewport. The fix refits after the visible nodes are measured and wraps dense file groups across columns. The same Flask scenario passed on the rebuilt frontend. The expanded regression also scrolls the canvas into the document viewport before checking that a filtered node is on screen and clickable. [Live suite](../apps/web/tests/m4-release.live.ts) · [Graph regression](../apps/web/tests/dependency-graph.spec.ts)

## Environment and commands

Windows 11, Python 3.12.4, Node 22.18.0, npm 11.6.4, Git 2.51.0 for Windows, FastAPI 0.141.1, Uvicorn 0.52.1, SQLAlchemy 2.0.51, SQLite 3.45.3, aiosqlite 0.22.1, Next.js 15.5.23, Playwright 1.66.1, and Chrome 159.0.8154.113.

| Check | Command and environment | Result |
| --- | --- | --- |
| Backend regression | From the repo root, `python -u -B -m pytest -p no:cacheprovider -p asyncio -q` with `DATABASE_URL=sqlite+aiosqlite:///:memory:`, an empty `GEMINI_API_KEY`, and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`. | 114 passed. |
| Clean backend install | Installed `requirements.txt` in a fresh Windows virtual environment, then ran `python -m pytest -q` against disposable file-backed SQLite. | SQLAlchemy 2.1.10 and greenlet 3.5.6 installed. All 114 tests passed. |
| Production build | From `apps/web`, `npm.cmd run build` with Next telemetry disabled. | Passed. |
| TypeScript | From `apps/web`, `node node_modules/typescript/bin/tsc -p tsconfig.json --noEmit --incremental false --pretty false`. | Passed. |
| Browser regression | From `apps/web`, `npm.cmd run test:e2e -- --workers=2` with `PLAYWRIGHT_CHANNEL=chrome` and Next telemetry disabled. | Seven passed in 16.6 seconds against mocked API responses. |
| Live browser smoke | From `apps/web`, `npx.cmd playwright test --config playwright.live.config.ts --reporter=list` with `PLAYWRIGHT_CHANNEL=chrome` and `REPOLENS_SMOKE_DB` set to a fresh temporary SQLite file. Playwright ran `python -B -m uvicorn apps.api.app.main:app --host 127.0.0.1 --port 8000` and `npm run start -- --hostname 127.0.0.1 --port 3100`. CORS allowed the loopback frontend. Gemini was disabled. | Three passed in 1.8 minutes. |
| SQLite legacy upgrade | `python -B -` with a script that backed up the read-only workspace DB into a temporary SQLite file, pointed `DATABASE_URL` at the copy, and called `init_db()` twice. | All 56 snapshot IDs and checked row counts were preserved. The obsolete uniqueness constraint was removed, and the version index was created. Foreign-key violations remained zero. The first run hit a Windows cleanup lock after the assertions. Closing the handles explicitly produced a clean rerun. |

Reproduction steps for the live suite are in the [development guide](DEVELOPMENT.md#live-m4-release-smoke).

## Open release gates

- **Hosted GitHub Actions** — The [first run for `dd373ff`](https://github.com/harshz05/RepoLens/actions/runs/52087296798) passed frontend checks. Its backend job failed during pytest collection because the runner's clean install lacked `greenlet`. The dependency is now declared through `sqlalchemy[asyncio]` in `requirements.txt`.
- **PostgreSQL migration** — The workspace uses SQLite. No Docker CLI or service, PostgreSQL executable, configured endpoint, or listener on loopback port 5432 was found. Run the startup upgrade on disposable PostgreSQL databases with both the legacy and fresh schemas, then verify row and reference preservation and repeated snapshot publication.
- **Known limits** — This run exercised local deterministic embeddings and static audit output. It did not verify live Gemini. Progress recovery relies on persisted state and the current in-process worker and event broker. Full graph payloads are still loaded in the browser. Static edges and rule outputs require engineering review.
