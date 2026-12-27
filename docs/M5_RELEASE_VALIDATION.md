# M5 release validation

## Local checks

Windows 11, Python 3.12.4, Node 22.18.0, npm 11.6.4, Git 2.51.0 for Windows, Next.js 15.5.23, Playwright 1.66.1, and Chrome 159.0.8154.113.

| Check | Command and environment | Result |
| --- | --- | --- |
| Backend regression | From the repo root, `python -u -B -m pytest -p no:cacheprovider -p asyncio -q` with `DATABASE_URL=sqlite+aiosqlite:///:memory:`, an empty `GEMINI_API_KEY`, and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`. | 116 passed in 44.15 seconds during release verification. |
| Backend regression after the Python import fix | From the repo root, `python -B -m pytest -q` with `DATABASE_URL` set to a fresh file-backed SQLite database and an empty `GEMINI_API_KEY`. | 117 passed in 49.67 seconds. |
| Production build | From `apps/web`, `npm.cmd run build` with `NEXT_TELEMETRY_DISABLED=1`. | Passed. |
| TypeScript | From `apps/web`, `node_modules\.bin\tsc.cmd --noEmit --incremental false`. | Passed. |
| Browser regression | From `apps/web`, `npm.cmd run test:e2e -- --workers=2` with `PLAYWRIGHT_CHANNEL=chrome` and `NEXT_TELEMETRY_DISABLED=1`. | 8 passed in 22.0 seconds during release verification. |

The backend suite uses actual Git fixtures for additions, renames, binary edits, deletions, and a graph cycle. It checks direct and transitive callers, repository isolation, report reuse, historical graph links, and accepted and rejected model responses. A 127-file comparison preserves all file counts while returning details for 120 files. That fixture also distinguishes an indexed text file with no parser from Git ranges in an excluded directory.

The release review added checks for an unvisited caller past the depth limit, file details omitted by the byte and line budgets, and a historical path to a pure rename. The rename answer cites its own definition and dependency, with no edit citation supplied by another file. The comparison algorithm version was advanced so repeated comparisons regenerate reports with the corrected truncation semantics.

## Live workflow

From `apps/web`, run `npx.cmd playwright test --config playwright.live.config.ts m5-impact.live.ts --reporter=list` with `PLAYWRIGHT_CHANNEL=chrome`, `NEXT_TELEMETRY_DISABLED=1`, `GIT_TERMINAL_PROMPT=0`, and `REPOLENS_SMOKE_DB` set to a new temporary SQLite file. The harness starts Uvicorn at `127.0.0.1:8000` and the production Next.js app at `127.0.0.1:3100`. Gemini is disabled in this harness. See the [development guide](DEVELOPMENT.md#live-m5-change-impact-smoke).

Both live tests passed again on `c7ffd97` in 2.0 minutes. Each indexed the two selected commits, observed completed worker progress, compared the snapshots, checked cache reuse and the exact edges in the existing graph, and opened a citation at its indexed commit and line.

The first live run indexed, compared, and opened impact chat for both commit pairs, then timed out on a test locator that expected only a starting line in citation labels. The locator now checks the rendered start and end lines before opening the citation.

| Repository | Base → target | Changed files | Changed symbols | Consumer results | Cold / cached |
| --- | --- | ---: | ---: | ---: | ---: |
| Flask | `05e9c6bd630ecf4ec0ec884b1fc7901663737bc7` → `49943b5a94413a530761350f04e896f76e8d620e` | 19 | 35 | 156 | 4,535 / 130 ms |
| Ky | `58233f13203747698c99cc94a8b1b20a6c9925bf` → `1feef4d0774c3704a5bf1e36f3c9f4e10367b72a` | 58 | 311 | 35 | 6,167 / 96 ms |

Both reports flagged truncated detail during release verification. Flask's earlier run returned the same counts without the truncation flag. Timings are individual end-to-end comparison requests from one machine. Cold requests include shallow Git fetches and exclude prior ingestion. Cached requests reuse the stored report by repository, ordered snapshot pair, and algorithm version.

## Hosted GitHub Actions

[Run 52116446502](https://github.com/harshz05/RepoLens/actions/runs/52116446502) on `b973dc7` passed the frontend job. Backend pytest reported 115 passed and one failure. The failing historical rename case exposed an order-dependent Python module lookup: `uses_old_module.py` could shadow the exact module `old_module.py`.

The resolver now prefers exact file and package paths and allows a source-root suffix only when it uniquely matches a complete module path. The regression explicitly supplies the lookalike before the real module and checks ambiguity. Existing snapshots need re-indexing to regenerate their graph edges.

[Run 52117060972](https://github.com/harshz05/RepoLens/actions/runs/52117060972) passed both jobs on `c7ffd97`. The Ubuntu backend ran pytest against file-backed SQLite. The Ubuntu frontend completed a clean npm install, production build, TypeScript check, and Chromium browser regressions.

## Release gates and limits

- **PostgreSQL migration remains deferred.** The M4 gate still requires a real PostgreSQL instance and fresh and legacy schema checks. The local M5 run uses SQLite. See [M4 release validation](M4_RELEASE_VALIDATION.md#open-release-gates).
- **Live Gemini** — Model-result validation is tested with controlled responses. The live browser suite verifies the deterministic, source-linked fallback.
- **Analysis coverage** — An uncached compare requires both Git objects from the remote. File classification uses bounded Git rename detection. Line, file, and graph budgets limit detail. Recorded consumers can omit unresolved and runtime dependencies, and each affected symbol retains one shortest path per snapshot. HTTP entrypoint detection is limited to recognized Python conventions. Export evidence for TypeScript requires a snapshot indexed with the updated extractor.
