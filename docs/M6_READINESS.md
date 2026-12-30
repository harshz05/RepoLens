# M6 production readiness audit and roadmap

## Verified baseline

Local `main`, GitHub `main`, and the completed M5 workflow all point to `5d17f45`. Both hosted jobs passed. The release record reports 117 local backend tests, eight browser regressions, a production build, a TypeScript check, and two live M5 scenarios with pinned Flask and Ky commits. M4 separately verified a real SQLite ingestion-to-audit workflow, failed-clone retry, preservation of a prior snapshot, and an upgrade of a copied SQLite database. [Hosted workflow](https://github.com/harshz05/RepoLens/actions/runs/52117313513) · [M4 validation](M4_RELEASE_VALIDATION.md) · [M5 validation](M5_RELEASE_VALIDATION.md)

The live M5 comparisons recorded 4,535 ms cold and 130 ms cached for Flask, and 6,167 ms cold and 96 ms cached for Ky. These were individual requests on one machine. Cold requests included Git fetches and excluded ingestion. Both reports flagged bounded detail. There are no measured latency percentiles, large-repository memory ceilings, concurrent throughput results, PostgreSQL migration results, or live Gemini results in the release evidence.

This audit inspected source and test configuration, checked GitHub, and compiled one local SQLAlchemy schema without connecting to a database. It did not rerun the release suites or start the application. The shell had `asyncpg` but no importable `pgvector` Python package, no Docker or `psql` command, no exported `DATABASE_URL` or `GEMINI_API_KEY`, and no reported listener on port 5432. No existing database was opened.

## M5 implementation and gaps at audit time

### PostgreSQL, vectors, and migrations

- **Implemented and verified on SQLite.** Completed-version reads are explicit. Ingestion publishes derived records and completion in one transaction. The latest-snapshot composite index and foreign keys are declared in the ORM. The legacy SQLite rebuild was tested for repeated commits and reference preservation. SQLite's application engine currently leaves foreign-key enforcement at its default off, so migration checks do not demonstrate the same enforcement during ordinary writes. [Session setup](../packages/db/session.py) · [Snapshot selection](../packages/db/snapshots.py) · [ORM](../packages/db/models.py) · [SQLite migration test](../tests/test_snapshot_migration.py)
- **Partially implemented for PostgreSQL.** The async driver is declared. Startup tries to provision the vector extension in a savepoint and suppresses any failure. The client-side `pgvector` package is optional in the ORM and absent from `requirements.txt`. Compiling `CodeChunk` with the PostgreSQL dialect in this environment produced `embedding TEXT`. An installed extension and a native vector column are separate requirements. With the optional adapter present the ORM declares a fixed dimension of 768, while provider configuration accepts other dimensions. Native type creation, vector round trips, driver result shapes, dimensionality checks, and migration of existing text vectors remain unverified. [Requirements](../requirements.txt) · [Vector type](../packages/db/models.py) · [Provider configuration](../packages/code_intel/embeddings/provider.py)
- **Missing a repeatable PostgreSQL upgrade contract.** Startup uses `create_all`, best-effort SQLite column additions, and a targeted snapshot uniqueness migration. The PostgreSQL branch detects the old column pair and attempts to drop a specific constraint name. It has no schema revision history, legacy PostgreSQL fixture, explicit application versus migration role, or tested rollback and restore procedure. Existing PostgreSQL columns would not be converted by `create_all`. Mixed startup and DDL also leave simultaneous starts and required privileges untested. [Startup](../packages/db/session.py) · [Legacy migration](../packages/db/snapshot_migration.py) · [ADR-002 and ADR-029](ARCHITECTURE_DECISIONS.md)

### Ingestion, audit, and worker reliability

- **Implemented.** Shallow Git clone or pinned-SHA checkout, timed Git commands, source path filters and a 1 MiB per-file ceiling, AST extraction, graph resolution, and batched provider requests. A conditional update claims an ingestion run. Ordinary failures roll back the draft, record failure, and leave the previous completed snapshot readable. Audits batch source reads by 100 files, report coverage, and keep findings when partial coverage prevents a health score. [Ingestion](../services/worker/ingestion_worker.py) · [File scan](../packages/code_intel/file_filter.py) · [Git runner](../packages/code_intel/git.py) · [Audit worker](../services/worker/audit_worker.py) · [Failure regression](../tests/test_audit_foundation.py)
- **Resource pressure is visible in source.** A whole checkout precedes filtering. Scanning, file reads, Tree-sitter, graph construction, and chunk assembly run synchronously within an async ingestion task. Source, extracted contexts, graph rows, chunks, and all vectors coexist before publication. Progress commits occur every ten files. There is no demonstrated total checkout, file-count, source-byte, chunk, or per-process memory envelope. Audit batches limit source per round trip, while the full graph and finding sets remain resident. Add long-chain and high-fanout fixtures to exercise recursive coupling analysis and graph costs. [Ingestion](../services/worker/ingestion_worker.py) · [Audit worker](../services/worker/audit_worker.py) · [Coupling](../packages/code_intel/quality/coupling.py)
- **Persisted status is distinct from durable execution.** FastAPI commits queued rows before registering in-process callbacks. The requested detached SHA and audit AI option are passed through those callbacks. There is no persistent dispatch or restart reconciler, lease, global concurrency cap, or bounded retry policy for jobs. Audit execution sets `IN_PROGRESS` without the ingestion worker's conditional claim. A process exit can strand jobs, and duplicate audit execution has no equivalent claim guard. SSE sends one persisted status, then waits for a process-local broker with an unbounded queue. A connection on a different instance can receive heartbeats without the terminal event. These are source-derived failure risks that require fault injection. [Dispatch and SSE](../apps/api/app/api/v1/repositories.py) · [Ingestion claim and broker](../services/worker/ingestion_worker.py) · [Audit lifecycle](../services/worker/audit_worker.py)

### Database queries, retrieval, graph, and change impact

- **Repository list and detail are early profiling targets.** The list selects a snapshot and executes aggregates per repository. Detail issues a symbol query per file and serializes the full file and symbol set. Graph loads all matching file, symbol, and edge rows when no scope is supplied, and the main browser graph filters and lays out the response locally. The impact-path view already scopes symbol IDs. Findings paginate in SQL, though deep offsets still incur skip work. Existing file, symbol, caller, callee, and finding indexes provide starting points. Measure query counts, bytes, and PostgreSQL execution plans before changing indexes or defaults. [Repository routes](../apps/api/app/api/v1/repositories.py) · [React Flow view](../apps/web/components/DependencyGraph.tsx) · [Indexes](../packages/db/models.py)
- **RRF is implemented. Database-accelerated retrieval remains open.** Exact matching requests chunks per matching symbol. Keyword matching uses leading-wildcard `ILIKE` and ranks materialized matches. Semantic search loads candidate chunks and vectors, computes cosine and sorts in Python, and invokes the synchronous query embedder inside an async handler. Semantic, exact, and keyword signals execute sequentially. One-hop context caps returned neighbors after fetching matching edges. Return limits therefore bound the response more than the work. There is no native vector SQL ranking, HNSW search, or trigram query in these paths. Filter behavior also needs golden tests across all three signals before changing where top-k is applied. [Exact search](../packages/code_intel/retrieval/exact_matcher.py) · [Keyword search](../packages/code_intel/retrieval/keyword_search.py) · [Semantic search](../packages/code_intel/retrieval/semantic_search.py) · [RRF](../packages/code_intel/retrieval/hybrid_engine.py) · [Graph expansion](../packages/code_intel/retrieval/context_expansion.py)
- **Impact uses bounded Git and graph detail and caches completed reports.** Git classification, limited blob/range analysis, historical paths, and truncation reporting are tested. The request releases its database transaction before Git work, and the unique cache key handles competing inserts. Parallel cache misses can still duplicate fetch, parsing, and traversal before the insert. Cold fetch time depends on the remote, and output limits do not establish a temporary-disk or process-memory ceiling. Measure cold, warm, same-key concurrent misses, and high-fanout traversal separately. [Impact route](../apps/api/app/api/v1/impact.py) · [Git limits](../packages/code_intel/impact/git_diff.py) · [Traversal](../packages/code_intel/impact/analysis.py) · [Regressions](../tests/test_change_impact.py)

### Gemini and grounded answers

- **Implemented and exercised offline.** The embedding adapter supports REST batching and retries. Offline retrieval, chunk and citation persistence, ordinary chat citation validation, and impact evidence-ID validation have regression coverage. M5 exercised the deterministic impact response against the real API and UI. Audit AI advice is opt-in. [Embedding tests](../tests/test_embedding_provider.py) · [Grounding tests](../tests/test_rag_grounding.py) · [Impact grounding](../packages/code_intel/impact/explanation.py) · [Audit advisor](../packages/code_intel/audit/ai_advisor.py)
- **Provider identity is a correctness risk.** Both no-key embeddings and per-batch API fallbacks can retain the configured Gemini model name and dimension. The stored metadata can therefore accept a mixed embedding space or a query vector from the wrong provider. The adapter also pads or truncates returned vectors. Reindex calls the synchronous provider from the API path, changes existing vector rows, and can promote snapshot metadata after updating only the returned prefix. Validate actual provider identity and dimensions, and make replacement publication all-or-nothing. [Provider](../packages/code_intel/embeddings/provider.py) · [Reindex](../services/worker/ingestion_worker.py) · [Compatibility check](../packages/code_intel/retrieval/semantic_search.py)
- **Grounding guarantees differ.** Ordinary chat validates links against retrieved ranges but persists and returns the generated prose even if citation validation rejects every link. Its prompt fences source text but interpolates path, symbol, and graph metadata without the escaping used in impact chat. Impact chat rejects unsupported evidence IDs and can return an evidence summary. Both paths validate references or coordinates. Claim support and behavior against untrusted source require dedicated checks. No live provider model, budget, timeout, or quota behavior has been verified. API keys travel in provider request URLs today, so inspect error handling and telemetry redaction before enabling hosted calls. [Chat service](../packages/code_intel/rag/service.py) · [Prompt assembly](../packages/code_intel/rag/prompt_builder.py) · [Citation validator](../packages/code_intel/rag/citation_validator.py) · [Impact explanation](../packages/code_intel/impact/explanation.py)

### Deployment, observability, and evidence limits

- **The repository supports local development and clean CI builds.** Compose defines PostgreSQL and Redis with health checks. It has no application or worker service, and no application code uses Redis for dispatch or pub/sub. The FastAPI lifespan runs schema initialization and `GET /` returns a static healthy status. There is no database-backed readiness probe, configured tracing or metrics stack, or reproducible full-stack deployment definition. Some sample variables describe aspirational behavior, and the frontend API URL is public configuration. [Compose](../infrastructure/docker/docker-compose.yml) · [API startup](../apps/api/app/main.py) · [Environment example](../.env.example) · [Development guide](DEVELOPMENT.md)
- **The deployment boundary needs an explicit choice.** Repository and snapshot scoping and the CORS allow-list work as API boundaries. Neither authorizes a user. The current service exposes expensive write routes without an in-app authentication or admission policy, and repository analysis uses a local temporary checkout rather than a separate sandboxed worker. The initial target should be a private or access-controlled demonstration. Public or multi-user operation would require separately verified access control, quotas, and isolation. [API startup](../apps/api/app/main.py) · [Repository routes](../apps/api/app/api/v1/repositories.py) · [ADR-028](ARCHITECTURE_DECISIONS.md#adr-028-completed-snapshots-and-repository-scoped-resource-lookups)
- **Verification gaps.** CI runs backend pytest with SQLite and the browser suite with routed API fixtures. The separate real browser harness requires SQLite and disables Gemini. The repository has no regression job for PostgreSQL, load or soak harness, published query plans, measured code coverage, multi-instance recovery check, or live-provider release check. Keep the existing tests as the functional baseline and extend verification rather than replacing them. [CI](../.github/workflows/ci.yml) · [Live harness](../apps/web/playwright.live.config.ts) · [M4 and M5 release coverage](M5_RELEASE_VALIDATION.md)

## Prioritized implementation batches

These gates are proposed targets. Before optimizing, record hardware, database and extension versions, Git SHAs, provider mode, dataset sizes, request concurrency, and repetitions. Keep public pinned repositories for realism and a seeded synthetic corpus for repeatability. Change provisional targets only with a documented measurement or a stated deployment constraint.

| Order and dependency | Deliverables | Measurable exit criteria |
| --- | --- | --- |
| **1. PostgreSQL compatibility and integration**. First batch. | Add a disposable PostgreSQL 16 and vector-extension CI service alongside SQLite. Exercise the existing fresh and legacy startup paths before selecting a migration mechanism. Establish a versioned schema and role boundary, an explicit vector type and dimension contract, rules for legacy text vectors, and full-stack smoke coverage against PostgreSQL. Compare a small ordered migration runner with Alembic before adopting one. | CI runs fresh provisioning, migration twice, and backup/restore on seeded legacy data with stable IDs and zero orphaned evidence. Assert actual server version, column type, extension and dimensions, and exercise round trips, concurrent claim/publication, failed publication, repeat snapshots, source, retrieval, chat persistence, audit, and impact. An unsupported schema or missing extension fails visibly. SQLite CI remains green. |
| **2. Measure the baseline and bound ingestion**. Starts harness work alongside 1, then uses both engines. | Pin Flask and Ky commits, add a larger pinned public repo and seeded 1k/10k-file cases, and record file, byte, symbol, edge and chunk counts. Capture phase timings, peak RSS, temporary disk, progress write volume and event-loop delay. Separate external Git and provider time from local work. Use the results to choose input and resource budgets plus any batching or offloading changes. Preserve atomic snapshot visibility. | Run each tier at least three times on a named reference machine. As an initial demonstration target, complete the supported 10k-file fixture on a 2-vCPU, 4-GiB worker with peak RSS at or below 2 GiB, or document a lower measured supported limit before release. Oversized input terminates visibly under the configured limits, and completed source and audit evidence survive failed work. |
| **3. Durable execution and recovery**. Depends on 1 and the resource baseline from 2. | Persist full job inputs, attempts and progress. Implement bounded admission and execution, recoverable claims, retry classification and terminal errors. Compare database-backed claims with a broker against the required recovery behavior. Preserve existing endpoint and SSE contracts where possible and make status converge across instances. Apply the same publication and claim invariants to audit jobs. | Fault-inject process kills after enqueue, claim, and before publication, plus duplicate delivery and dependency outages. Across two dispatchers or workers, publish at most one result per logical run, keep earlier snapshots reachable, and recover or record a terminal state within 60 seconds of the configured stale-claim deadline. A 20-job burst respects the declared two-worker and queue limits. Reconnecting clients on another instance observe the terminal state. |
| **4. Optimize database and interactive paths**. Depends on 1–2 and can parallelize with 3 after baseline capture. | Capture query counts and `EXPLAIN (ANALYZE, BUFFERS)` for repository listing, detail, findings, graph, retrieval, and impact. Address verified N+1 and payload issues first. Benchmark native exact vector top-k, and consider HNSW or trigram indexing only if exact or current paths miss the target. Preserve filtered ranking and snapshot scope. Profile browser render and cold versus cached impact, including same-key concurrent comparisons. | On the pinned reference corpus and at five readers, collect at least 50 requests per interactive path. Provisional p95 targets are 500 ms for bounded metadata, graph, and cached impact, and 1 s for offline hybrid search at 100k chunks, with provider time reported separately. Bound the queries and returned rows for list/detail; report browser time, payload bytes, and cold impact separately. If approximate ranking is enabled, show at least 95% recall@10 against the exact ranking on the locked query set. |
| **5. Provider correctness and live AI**. Fault fixtures can start after 1. Live verification follows vector identity and request bounds. | Give deterministic and hosted vectors distinct identities along with model and dimension. Reject malformed responses and publish only compatible vector sets. Add explicit deadlines and fallback reasons. Strengthen ordinary chat's metadata fencing and answer acceptance, then run a credential-gated smoke for Gemini embeddings, chat, impact explanation, and opted-in audit advice. | Cover no key, quota/rate limits, timeout, partial or wrong-dimension embeddings, malformed responses, and invalid or unsupported citations. Zero mixed-space snapshot publications and zero out-of-snapshot links in the fixed evaluation set. Confirm at least one successful live call along each supported provider path, with model identity, timing, and cost or quota usage recorded without credentials or raw prompts. |
| **6. Reproducible private deployment and release gates**. Packaging can start after 1. Final sign-off depends on 2–5. | Pin deployable dependencies and define setup, explicit migrations, health/readiness, access boundary, backup/restore, rollback, retention, and worker limits. Expose correlated request, run and attempt identifiers plus stage, queue, latency, and error metrics. Use metrics captured in earlier batches before expanding telemetry infrastructure. | Bring up the stack from a fresh checkout on a second machine with documented commands. Demonstrate database outage readiness, restart recovery, backup restoration and historical evidence access. Run a 30-minute mixed ingestion/read soak within declared resource and access limits, with no unresolved jobs or unhandled request errors. Publish per-environment results and clearly list every unverified gate. |

### Recommendation

Start with Batch 1. Provision the disposable PostgreSQL 16 service and capture the current fresh and seeded-legacy behavior before changing migration code. Use that evidence to decide how to provision the extension, convert or regenerate stored vectors, and version the schema. PostgreSQL query plans, cross-process worker claims, and provider identity all depend on a verified storage contract. Keep the existing SQLite path as a supported developer baseline.

## Batch 1 PostgreSQL storage

Before implementation, offline compilation of the M5 ORM emitted `embedding TEXT` for the installed PostgreSQL dialect because the optional Python package was absent. The existing PostgreSQL startup tried to create the extension and suppressed errors. The legacy uniqueness upgrade could also leave a differently named constraint in place. This was source and compiler evidence. Docker and `psql` were unavailable in the Windows workspace, and WSL access was denied, so a hosted service was used for server execution.

Revision 1 requires an administrator-provisioned `vector` extension and the pinned Python adapter. It can initialize a fresh schema or upgrade a representative older schema with text embeddings and repository/commit uniqueness. The initializer serializes application starts, keeps IDs and references in place, and adds a native dimension check before recording the revision. Existing fixed-dimension native columns are also accepted by the migration code. The populated hosted fixture concentrates on the old text path. Unparseable legacy values or inconsistent dimensions fail the transaction and need an explicit data repair or restore before retrying.

PostgreSQL stores single-precision native vectors and SQLite stores JSON text. Provider identity, model, and dimension must agree between the active provider, snapshot, and chunks. Old provider provenance remains unknown, even where the legacy model name says Gemini. Exact search and indexed source still work. Reindex before using semantic search or hybrid chat. With no key, new indexes are labelled `repolens/deterministic-token-hash-v1`. A configured Gemini provider rejects malformed or partial vectors and stops on request failure without substituting local vectors. Search ranking continues in Python. [ADR-036](ARCHITECTURE_DECISIONS.md#adr-036-version-postgresql-storage-and-record-embedding-provenance) · [pgvector mixed dimensions](https://github.com/pgvector/pgvector#can-i-store-vectors-with-different-dimensions-in-the-same-column)

To run the PostgreSQL cases locally, launch the same image against a fresh test-only database. The test suite guards the database name and creates its own temporary schemas. Run from the repository root after installing `requirements.txt`.

```powershell
docker run --rm -d --name repolens-pg-test -e POSTGRES_USER=repolens_test -e POSTGRES_PASSWORD=integration-only -e POSTGRES_DB=repolens_test -p 127.0.0.1:55432:5432 pgvector/pgvector:0.8.2-pg16
docker exec repolens-pg-test pg_isready -U repolens_test -d repolens_test
$env:REPOLENS_PG_TEST_URL = 'postgresql+asyncpg://repolens_test:integration-only@127.0.0.1:55432/repolens_test'
python -m pytest -q -s tests/test_postgres_storage.py
Remove-Item Env:REPOLENS_PG_TEST_URL
docker stop repolens-pg-test
```

Wait for `pg_isready` to succeed before running pytest. For a non-test deployment, provision `CREATE EXTENSION vector;` with the administrative role and run `python -c "import asyncio; from packages.db.session import init_db; asyncio.run(init_db())"` with the migration role and the target `DATABASE_URL`. Run schema changes during maintenance and take a backup first. Use the application role after initialization. Backup and restore, deployment role grants, full browser smoke on PostgreSQL, and live Gemini are separate checks.

### Verification results

[GitHub Actions run 52263960631](https://github.com/harshz05/RepoLens/actions/runs/52263960631) passed on implementation commit `ed1dadd`. The branch is `m6/postgres-storage`.

| Environment | Command | Actual result |
| --- | --- | --- |
| Local Windows, Python 3.12.4, SQLite 3.45.3, Python pgvector 0.4.2 | `python -B -m pytest -p no:cacheprovider -p asyncio -q` with `DATABASE_URL=sqlite+aiosqlite:///:memory:`, empty `GEMINI_API_KEY`, and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` | 123 passed, six PostgreSQL cases skipped, 36.66 s |
| Hosted Ubuntu, file-backed SQLite | `python -m pytest -q` with the workflow's SQLite URL | 123 passed, six PostgreSQL cases skipped, 3.54 s |
| Hosted Ubuntu, **PostgreSQL 16.14** with **pgvector 0.8.2** | `python -m pytest -q -s tests/test_postgres_storage.py` with the service's `REPOLENS_PG_TEST_URL` | Six passed, 1.86 s |
| Hosted Ubuntu, frontend | `npm ci`, `npm run build`, `npx tsc --noEmit --incremental false`, and `npm run test:e2e` with installed Chromium | Job passed |

The PostgreSQL tests verified failure when the extension was unavailable on the search path, concurrent fresh startup, the actual native column type, vector dimensions and round-trip values, and provider/model metadata. They upgraded a populated legacy text schema twice and verified that the linked repository, snapshot, file, source, symbol, and chunk survived. Invalid encoding and inconsistent dimensions each rolled back the attempted upgrade. The concurrent publication test verified that a reader saw the previous completed snapshot while two writers held uncommitted evidence, then saw one published snapshot after the other rolled back. The API rejected evidence access through an unrelated repository.

Initial local runs failed because a test fixture referenced its provider factory before a function-local import. Moving the import fixed the fixture. The final local and hosted test paths passed. The requested Batch 1 exit criteria are met for the tested PostgreSQL fixture and SQLite baseline.

## Batch 2 performance and resource limits

Batch 2 meets its exit criteria. Serial baseline and final runs cover ingestion, repository detail, semantic ranking, graph API and Chrome rendering, and change impact. The 5,000-file boundary and 5,001-file rejection were exercised. The repository-detail evidence matched at every compared size, and the same-snapshot graph comparison retained byte-identical responses while reducing median cursor-path latency. Local SQLite, TypeScript, Next.js, and Chrome checks passed. Hosted SQLite, PostgreSQL 16 with pgvector, and frontend checks passed on `25b4ddd`. [Batch 2 performance validation](M6_PERFORMANCE.md) · [Hosted CI](https://github.com/harshz05/RepoLens/actions/runs/52333151916)

The evidence covers single-process ingestion on the measured laptop, graph previews on the measured browser, and database compatibility in the hosted fixture. PostgreSQL throughput and query plans, peak resource use under concurrent jobs, and live Gemini latency and retrieval quality remain unmeasured. Repository detail still serializes the complete indexed file and symbol list.

## Batch 3 durable jobs and recovery

Previously the API stored status, registered a FastAPI background callback, and passed some job inputs only in memory. Progress subscribers and their per-connection queues lived in the API process. An ordinary caught exception rolled back draft evidence, but a process exit could strand the run. The Redis service in Compose had no application dispatch or progress role.

### Lifecycle and recovery

| Transition | Behavior |
| --- | --- |
| Submit → `QUEUED` | The request transaction admits the job, persists its inputs, and creates the run. Ingestion gets a separate pending snapshot. Queue-full requests return 503 with `Retry-After` and make no draft. |
| Claim → `IN_PROGRESS` | An atomic update assigns an attempt number, owner token, and lease deadline. PostgreSQL skips locked candidate rows. SQLite serializes writes. The worker renews the lease through a separate session every third of the lease period. |
| Transient error → `QUEUED` | The worker rolls back evidence, records the error, and schedules a retry with exponential delay capped at 30 seconds. Timeout, exhausted transient embedding requests, and operational DB errors are eligible. Other application errors are terminal. |
| Expired lease → new attempt or `FAILED` | A replacement clears the old ownership by assigning a new token. The worker restarts from the saved inputs. Exhaustion records a terminal failure without starting another pipeline attempt. |
| Publish → `COMPLETED` | The worker verifies ownership and holds the lock through a single commit of evidence, terminal status, and queue removal. A failed or stale worker cannot publish partial evidence. |

Defaults are 100 active jobs including leases, three attempts, a 120-second lease, and one SQLite or two PostgreSQL slots per worker process. Idle slots check for due work once per second. Recovery needs an available worker and database. Ingestion retries reuse the commit once the worker resolves and persists it. Earlier failures can still resolve a moved branch. Audits retain their input snapshot and AI option while queued or running. Schema revision 2 marks unfinished legacy work as failed because old callback inputs are unavailable. Stop old process versions before applying it. [Runtime setup](DEVELOPMENT.md#3-running-backend-services) · [ADR-038](ARCHITECTURE_DECISIONS.md#adr-038-use-database-leases-for-durable-jobs-and-progress)

Any API instance can send the current persisted run state on connect and poll for changes, including progress resetting on a retry. The browser reconnects automatically and caps its local ingestion log at 120 entries. The server retains one current progress record per run and deletes the queue entry on completion or terminal failure. It can coalesce intermediate stages. Historic domain runs and indexed evidence follow their existing lifetime.

### Recovery boundaries

- A worker crash can repeat Git, parsing, or charged provider calls. Only evidence publication is protected against duplicate attempts for the same run. Submitting twice creates two logical runs.
- Jobs restart from their inputs after a crash, and users have no cancellation endpoint. A hard process kill can leave a temporary checkout or a Git child process behind. A long synchronous stage can delay renewal and cause another worker to restart the attempt once the lease expires.
- Per-process slots bound concurrency locally. Total simultaneous work depends on worker process count. The shared admission cap limits all active jobs but does not provide per-user quotas.
- Recovery waits for a healthy database and worker. Active SSE connections each query the database once per second. Retention of historic evidence, aggressive CPU or disk limits, and deployment-level monitoring are separate work.

### Validation commands

- Windows SQLite from the root with `DATABASE_URL=sqlite+aiosqlite:///:memory:`, an empty `GEMINI_API_KEY`, and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`. Run `python -B -m pytest -p no:cacheprovider -p asyncio -q`.
- Real PostgreSQL 16 and pgvector on GitHub Actions with `REPOLENS_PG_TEST_URL` set to the disposable database. Run `python -m pytest -q -s tests/test_postgres_storage.py`.
- Windows Chrome from `apps/web` with `PLAYWRIGHT_CHANNEL=chrome`. Run `npm.cmd run build`, `node_modules\.bin\tsc.cmd --noEmit --incremental false`, and `npm.cmd run test:e2e -- --workers=2`.

The [process restart test](../tests/test_durable_jobs.py) submits through API A, observes queued and live progress through API B, kills a worker with uncommitted evidence, and reconnects to a restarted API. A new worker publishes the same run and its pinned commit exactly once. It also executes an audit with the stored AI-review flag. The SQLite burst test exercises the real queue with two worker slots and 20 test operations. PostgreSQL tests cover revision 1 upgrades, locked candidates, competing claims, stale ownership, concurrent admission, transactional publication retry, and expired final attempts. [PostgreSQL tests](../tests/test_postgres_storage.py) · [Chrome reconnect test](../apps/web/tests/ingestion-progress.spec.ts)

The final local SQLite suite ran on Windows 11 with Python 3.12.4 and passed 127 tests in 73.44 seconds. Ten PostgreSQL-only cases skipped locally. The production build, standalone TypeScript check, and 11 installed Chrome browser tests passed. An initial production build caught a nullable progress state in the browser log code. The final build passed after correcting the type guard. The two-file benchmark smoke also passed with `python -B -m benchmarks.workload --files 2 --repeat 1 --only ingestion`.

The live Flask smoke ran the production browser, FastAPI, and the independent worker with a fresh file-backed SQLite database and local embeddings. It indexed commit `49943b5a94413a530761350f04e896f76e8d620e`, audited all 224 files, and verified graph and indexed-source navigation. The command completed one test in 41.2 seconds.

```powershell
# Run from apps/web after a production build.
$smokeFile = Join-Path $env:TEMP ('repolens-m6-durable-live-' + [guid]::NewGuid().ToString('N') + '.db')
$env:REPOLENS_SMOKE_DB = 'sqlite+aiosqlite:///' + $smokeFile.Replace('\', '/')
$env:PLAYWRIGHT_CHANNEL = 'chrome'
node_modules\.bin\playwright.cmd test --config playwright.live.config.ts m4-release.live.ts --grep 'pallets/flask publishes' --reporter=list
```

On `d72d3d8`, hosted CI ran SQLite with 127 passed and ten skipped in 14.85 seconds. The disposable database reported PostgreSQL 16.14 and pgvector 0.8.2. All ten PostgreSQL cases passed in 5.17 seconds. The frontend job passed its production build and standalone TypeScript check and ran 11 Chromium regressions in 5.8 seconds. A local PostgreSQL service was unavailable. [Hosted Batch 3 CI](https://github.com/harshz05/RepoLens/actions/runs/52352027748)

Batch 3 meets the recovery exit criteria for this environment. The tests recovered queued work after API restart, rolled back evidence from a killed worker, rejected stale ownership, and observed the same run across API instances. The hosted PostgreSQL suite separately verified its locking, retries, migration, and publication semantics.

## Batch 4 PostgreSQL query scalability

The starting point is `afffe37`. Batch 2 already removed the repository detail symbol N+1 and bounded the graph and semantic candidate sets. Those measurements were on SQLite. Batch 3 added independent worker connections and frequent short queue and progress transactions.

- **Repository and graph reads** — Detail uses a snapshot-scoped symbol query and still returns every indexed file and symbol. Repository listings issue aggregate reads per repository. Graph reads scope the snapshot and bound result rows, but ordering and filtering can still process additional rows in PostgreSQL. [Repository routes](../apps/api/app/api/v1/repositories.py)
- **Retrieval** — Exact search loads scoped file IDs, queries matching symbols, then fetches chunks once per matching symbol. Full chunk selection includes the vector and can implicitly load its symbol. Keyword ranking also materializes full chunks. Semantic search projects vectors in batches and fetches winner metadata separately. RRF fuses three ordered result lists and dependency expansion handles the winning symbols. [Retrieval code](../packages/code_intel/retrieval/)
- **Indexes and worker traffic** — Files are indexed by snapshot, symbols and chunks by file, and dependencies by caller and callee. The existing impact cache uses a unique version-pair and algorithm key. PostgreSQL session creation currently uses SQLAlchemy pool defaults. Worker claim, heartbeat, and final publication use separate transactions. [Indexes](../packages/db/models.py) · [Impact](../apps/api/app/api/v1/impact.py) · [Sessions](../packages/db/session.py) · [Worker](../services/worker/runner.py)

The PostgreSQL harness seeds two snapshots of 500 and 5,000 files each in successive runs, with one symbol and one 768-dimensional vector per file. It counts actual application SELECTs and saves their PostgreSQL `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` plans. The same fixture drives serial and five-reader samples. The native vector probe is a separate measurement. It does not represent an application change or real-world retrieval quality.

```bash
# Use a fresh disposable PostgreSQL 16 database named repolens_test.
python -m benchmarks.postgres_queries --sizes 500 5000 --repeats 20 --readers 5 --output postgres-query-plans.json
```

Set `REPOLENS_PG_TEST_URL` to that database's `postgresql+asyncpg` URL. The two comparison runs executed the harness after PostgreSQL integration tests and uploaded the complete plans. To reproduce in Actions, manually run CI with `capture_query_plans` enabled. The baseline used PostgreSQL 16.14, pgvector 0.8.2, 4 MB `work_mem`, and a four-CPU runner. The five-reader benchmark uses a five-slot pool with overflow disabled. The application pool stays at SQLAlchemy defaults. [Baseline workflow and artifact](https://github.com/harshz05/RepoLens/actions/runs/52476805160)

At 5,000 files, the baseline exact request executed 2,005 SELECTs. Its single symbol scan returned 1,000 rows and discarded 9,000. Individual indexed chunk and symbol lookups were fast and repeated for every match. Keyword search transferred full chunk rows for 5,000 matches and then loaded symbols implicitly. Its leading-wildcard scan executed in 7.43 ms in the isolated plan while the request median was 1,198.47 ms. The list read transferred 5,000 file rows for each snapshot just to count files and lines. PostgreSQL already used `idx_files_repo_ver` to scope those reads.

The native cosine probe used a scoped hash join, a sequential chunk scan, and top-k sorting. At 5,000 files it returned ten rows with an 18.27 ms plan execution time and 15,556 shared-buffer hits. Production semantic search streamed 5,000 eligible vectors to Python and took about 915 ms at the median. The probe did not apply the application's provenance checks, zero-vector behavior, score clamping, or admission contract. The batch keeps the exact ranker and adds no index or approximate recall claim.

### Measured comparison

Baseline `75f7592` and optimized `d631f5a` ran the same harness on separate four-CPU Ubuntu GitHub Actions runners with the same database versions and settings. Latencies are application wall times. API calls use in-process ASGI and exclude network transport. Retrieval timings include local embedding and dependency context where requested. Each measured path used 20 serial and 20 five-reader requests at each size. Treat small differences on unchanged paths as host or run variability. [Optimized workflow and artifact](https://github.com/harshz05/RepoLens/actions/runs/52478131281)

| Path | 500 files serial p50/p95 ms | 5,000 files serial p50/p95 ms | 5,000 files five-reader p95 ms | 5,000 files SELECTs |
| --- | ---: | ---: | ---: | ---: |
| Repository list | 22/27 → 7/8 | 303/378 → 20/25 | 1,573 → 46 | 11 → 11 |
| Repository detail | 26/94 → 26/67 | 357/465 → 293/349 | 2,068 → 1,511 | 7 → 7 |
| Graph | 28/32 → 29/32 | 73/175 → 67/114 | 373 → 308 | 5 → 5 |
| Symbol dependencies | 4/5 → 4/6 | 5/6 → 4/4 | 119 → 16 | 5 → 5 |
| Impact snapshot list | 2/2 → 2/2 | 3/3 → 2/2 | 9 → 7 | 2 → 2 |
| Exact plus context | 106/119 → 5/6 | 1,199/1,259 → 15/17 | 5,120 → 39 | 2,005 → 4 |
| Keyword signal | 84/149 → 7/13 | 1,198/1,270 → 41/42 | 6,394 → 117 | 13 → 2 |
| Semantic plus context | 77/86 → 74/80 | 915/953 → 832/892 | 4,397 → 3,748 | 7 → 7 |
| Hybrid plus context | 199/274 → 85/92 | 2,170/2,298 → 920/968 | 9,995 → 4,111 | 2,014 → 10 |
| Native cosine probe | 2/3 → 2/3 | 19/20 → 17/17 | 37 → 34 | 1 → 1 |

Exact now uses a hash join, file primary-key lookups, and a top-k sort. Its plan processed 1,000 scoped matches and emitted ten rows in 13.05 ms at the large size. PostgreSQL can now do those internal lookups within one statement. Keyword now uses a hash join for the text projection and existing chunk and file indexes to hydrate ten winners. Its first plan took 14.47 ms, slower than the 7.43 ms baseline scan. The request improved because it no longer transferred vectors or eagerly loaded symbols for 5,000 candidates. Listing now aggregates the 5,000 indexed file rows server-side and sends one language group per snapshot in this fixture. List query count still grows with repository count.

Measured relation storage was identical across variants at 6,340,608 and 55,828,480 bytes for the two sizes. The native vector plan used a 26 kB top-N sort, and the 5,000-file baseline detail sort used 801 kB. These are PostgreSQL plan-node measurements. Client RSS and total server memory were not measured.

### Correctness and concurrency

- Exact and hybrid returned ten correct `handle` identifiers at both sizes in both runs. Equal-score exact and keyword candidates now have stable tie-breaks within a snapshot. Their IDs and the resulting hybrid order can differ from the previously unspecified order. All fixture keyword candidates contained the measured phrase. Semantic top-ten IDs and ordering matched at both sizes. These synthetic checks do not measure relevance for natural-language queries.
- Backend regressions exercise exact identifiers, file fallback, lexical query count and projection, semantic scoring, RRF, caller context, source citations, and model and dimension compatibility.
- In PostgreSQL, five API searches during two uncommitted worker publications all read the previous completed snapshot. A separate single-slot test occupied the only connection, verified a checkout timeout after the configured wait, and confirmed a new checkout succeeded after release. The five-reader latency runs use a fixed pool and do not establish production connection capacity.

**Remaining scope** — Semantic vector transfer dominates the optimized hybrid path at large scope. Five-reader hybrid p95 is still above one second. The fixture has at most 5,000 eligible chunks per query, so it does not establish the earlier 100,000-chunk roadmap target. Keyword can still scan a whole snapshot and its pre-existing kind-filter behavior was kept. No approximate index, cache-hit or cold-impact traversal benchmark, or production pool change was made in this batch.

### Validation results

| Environment and command | Result |
| --- | --- |
| Windows, SQLite in memory. `python -B -m pytest -p no:cacheprovider -p asyncio -q` | 127 passed, 11 PostgreSQL-only cases skipped in 47.27 seconds |
| Hosted SQLite. `python -m pytest -q` | 127 passed, 11 skipped in 14.35 seconds |
| Disposable PostgreSQL 16.14 with pgvector 0.8.2. `python -m pytest -q -s tests/test_postgres_storage.py` | 11 passed in 3.82 seconds |
| Windows in `apps/web`. `npm.cmd run build` and `node_modules\.bin\tsc.cmd --noEmit --incremental false` | Both passed |
| Windows in `apps/web` with `PLAYWRIGHT_CHANNEL=chrome`. `npm.cmd run test:e2e -- --workers=2` | 11 passed in 25.0 seconds. Hosted Chromium also passed all 11. |

The first documentation-commit rerun exposed a citation fixture that required authentication evidence to appear first for a broad question. The updated regression still requires authentication evidence and also checks every citation against the indexed snapshot, file, valid source range, and persisted assistant message. [CI failure record](https://github.com/harshz05/RepoLens/actions/runs/52478805514)

Batch 4 meets the requested exit criteria for the measured workloads. The larger-scale hybrid p95 target from the original roadmap remains open.

## Batch 5 AI reliability and grounding

### Audit and decisions

- Batch 1 already separated deterministic embeddings from Gemini, recorded the provider, model and dimension on snapshots and chunks, rejected legacy unknown provenance for semantic ranking, and validated a complete replacement before writing it. The current [embedding adapter](../packages/code_intel/embeddings/provider.py) also canonicalizes Gemini model names and refuses a local embedding model override. Previously indexed Gemini rows with a bare model name may need reindexing to match the canonical name.
- Request timeouts, transport failures, quota or rate limits, and transient server errors have bounded retries. Authentication and other permanent HTTP failures exit immediately. Embedding requests use up to four attempts per batch with a ten-second client timeout and waits of one, two and four seconds. Durable worker limits apply separately. A failed batch leaves the snapshot unpublished. Reindex caps candidate work, uses a PostgreSQL snapshot-row lock, and validates the full replacement before updating vectors and provenance together. SQLite serializes writes. [Worker](../services/worker/ingestion_worker.py)
- Ordinary chat previously returned Gemini prose even when citations were discarded. Impact chat required evidence references but could still return unsupported prose. Now Gemini selects from server-validated snippets or stored impact facts. The server renders the response and rejects invalid selection output. Chat exposes `generated_by` and `fallback_reason`. The optional audit advice pathway retains its advisory label, uses role separation, and preserves rule-based remediation when Gemini fails. [Chat](../packages/code_intel/rag/service.py) · [Impact](../packages/code_intel/impact/explanation.py) · [Audit advice](../packages/code_intel/audit/ai_advisor.py)
- Generation requests use the key header, at most two attempts, and a 25-second enclosing deadline. Content, paths, identifiers, and graph metadata are fenced as untrusted data. Selection can still be steered toward irrelevant evidence. It cannot publish arbitrary model prose or create a new source citation. [Transport](../packages/code_intel/gemini.py) · [Gemini REST reference](https://aistudio.google.com/api-reference)

### Reproducible retrieval evaluation

Run `python -B -m benchmarks.retrieval_eval`. It creates a disposable SQLite database, stores eight seeded source files and symbols with stable IDs, and evaluates three identifier queries and three natural-language queries. A recorded login-to-authentication edge is checked when relevant. Metrics are macro-averaged. Precision divides hits by three even if fewer results were returned. The offline run used deterministic 768-dimensional vectors.

| Mode | Recall@3 | Precision@3 | MRR@3 | Expected dependency evidence |
| --- | ---: | ---: | ---: | ---: |
| Exact | 0.5000 | 0.1667 | 0.5000 | 1/2 |
| Semantic | 1.0000 | 0.3889 | 1.0000 | 2/2 |
| Hybrid | 1.0000 | 0.3889 | 1.0000 | 2/2 |

The offline answer returned three valid persisted citations, two of which matched the labeled authentication files. The corpus is deliberately small and terminology overlaps the query set. These results do not establish general relevance or a Gemini-versus-local quality comparison.

### Live validation

Run `python -B -m benchmarks.retrieval_eval --live` with `GEMINI_API_KEY` securely exported. The same synthetic fixture exercises the configured embedding and generation models, persisted vector identity and dimensions, retrieval, and validated citations. The command fails if it cannot obtain a Gemini evidence selection. The application defaults to `models/gemini-embedding-2` and `gemini-3.5-flash-lite`, with model overrides through `EMBEDDING_MODEL_NAME` and `GEMINI_CHAT_MODEL`. Availability depends on the project's model access and quota. [Embedding configuration](https://aistudio.google.com/docs/embeddings) · [Generation model](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite)

No configured key was available during validation. No live success, quota response, performance, or model quality is claimed. Transport-level fault tests simulate these failures without consuming real quota.

### Validation results and remaining limits

| Check | Observed result |
| --- | --- |
| `python -B -m benchmarks.retrieval_eval` | Two offline executions returned the same metrics and citation counts. |
| `python -B -m benchmarks.retrieval_eval --live` | Exited 2 at the missing-key check. No request was sent. |
| `python -B -m pytest -p no:cacheprovider -p asyncio -q tests/test_gemini_reliability.py tests/test_embedding_provider.py` | 30 passed on Windows. |
| `python -B -m pytest -p no:cacheprovider -p asyncio -q` with in-memory SQLite, empty `GEMINI_API_KEY`, and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` | 147 passed, 12 PostgreSQL-only tests skipped in 61.06 seconds. |
| `python -m pytest -q -s tests/test_postgres_storage.py` on hosted PostgreSQL 16.14 and pgvector 0.8.2 | 12 passed in 4.22 seconds. Malformed reindex preserved legacy vectors and a valid replacement updated their stored identity and dimension. |
| From `apps/web`, `npm.cmd run build`, `node_modules\.bin\tsc.cmd --noEmit --incremental false`, and `npm.cmd run test:e2e -- --workers=2` with `PLAYWRIGHT_CHANNEL=chrome` | Production build and TypeScript passed. Chrome passed 11 tests in 22.1 seconds, including both provenance labels. |

The hosted SQLite job passed 147 tests with 12 skipped, and hosted Chromium passed 11. An initial local run exposed an ORM lazy load after a projected reindex read. The completed implementation reads plain projected rows and updates the complete collection in one transaction. [Implementation CI](https://github.com/harshz05/RepoLens/actions/runs/52485407789)

There is no measured live quota behavior, model-access result, or live quality score. Evidence checks constrain published text and coordinates, while relevance still depends on retrieval and selection. Current application rendering favors inspectable locations and saved facts over free-form explanations. Reindex reserves a transaction and PostgreSQL snapshot lock during provider work. Embedding deadlines are per HTTP operation, and total job time depends on its batch count. The offline reliability and regression gates passed. The credential-gated live gate remains outstanding.

## Batch 6 — Private deployment and release validation

The Compose stack builds Next.js and a shared backend image, starts PostgreSQL 16 with pgvector, and runs a one-shot migration before serving API requests and claiming jobs. Nginx gates the UI and API with shared workspace authentication. Setup, backup and recovery commands are in the [deployment guide](DEPLOYMENT.md).

The deployment workflow builds the production container images and checks authentication, durable queue admission, SSE after worker restart and API readiness through a database restart. It runs the live browser against the stack and restores a logical backup into a separate database. Docker was unavailable on the Windows development host. No hosting access or live Gemini key was available.

### Local release checks

Windows, Python 3.12.4, Node 22.18.0 and Chrome. SQLite was in memory for backend regressions and a disposable file for the browser smoke. The browser smoke used actual Next.js, FastAPI and worker processes with public GitHub repositories and local embeddings.

| Command | Observed result |
| --- | --- |
| `python -B -m pytest -p no:cacheprovider -p asyncio -q`, with `DATABASE_URL=sqlite+aiosqlite:///:memory:`, empty `GEMINI_API_KEY` and `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` | 154 passed, 12 PostgreSQL-only tests skipped, 121.01 seconds. Includes readiness during database errors and worker draining. |
| `npm.cmd run build` from `apps/web` | Next.js production build passed. |
| `node_modules\.bin\tsc.cmd --noEmit --incremental false` from `apps/web` | Passed. |
| `npm.cmd run test:e2e -- --workers=2` from `apps/web`, with `PLAYWRIGHT_CHANNEL=chrome` | 11 passed in 24.3 seconds. |
| `npm.cmd exec -- playwright test --config=playwright.live.config.ts` from `apps/web`, with `PLAYWRIGHT_CHANNEL=chrome` and `REPOLENS_SMOKE_DB` pointing at a fresh file | 5 passed in 4.8 minutes. |
| `bash -n infrastructure/docker/validate-production.sh` | Smoke script syntax passed. |

The live browser verified ingestion progress, graph and exact source navigation, audits covering all 224 Flask files and 114 ky files in the fixtures, failed clone recovery with the previous snapshot preserved, and two comparisons with source-linked offline impact explanations. The local suite used SQLite and bypassed the production reverse proxy.

### Hosted release checks

The initial Batch 6 implementation is `6d65152`. The [initial GitHub Actions run](https://github.com/harshz05/RepoLens/actions/runs/52786442116) remained queued during local validation. Follow-up review corrected the Nginx upstream assignment order before its URI rewrite. PostgreSQL integration on the release revision, container build and startup, the PostgreSQL outage drill and backup/restore remain release gates until a run records results. The single-host deployment has no public URL. Live Gemini remains credential-gated.

### Interview notes for the audit

- **Atomic publication and recovery solve different problems.** A transaction protects readers from a partial index. Persisted inputs and recoverable claims address a worker disappearing after the request has completed. Demonstrate each by killing the process at different points while an older, readable snapshot exists.
- **A vector extension does not make retrieval indexed.** Verify the server extension, column type, model space, and actual query plan before claiming native search performance. Then compare the faster path against exact ranking and measure the read/write and storage trade-offs.
- **Citation existence is narrower than answer correctness.** A checked location proves which revision and lines the user can inspect. A labelled fallback, controlled provider faults, and a fixed question set are needed to show how the system behaves when the evidence is incomplete.
