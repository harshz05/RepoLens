# RepoLens Changelog

One entry per shipped commit/sprint, newest first.

## M6 Batch 6 — Private deployment and operational validation

- Package the frontend, API, migration and durable worker for a loopback-bound authenticated Compose deployment.
- Separate schema ownership from runtime PostgreSQL permissions and expose scoped health and structured request and job logs.
- Add graceful worker draining and a production-stack browser, recovery and database restore gate.

## M6 Batch 5 — AI reliability and grounding

- Validate provider responses and cap retryable failures while preserving embedding provenance.
- Render chat and impact answers from vetted evidence selections and label local summaries.
- Add a fixed retrieval evaluation with an explicit credential-gated Gemini mode.

## M6 Batch 4 — PostgreSQL query efficiency

- Capture PostgreSQL plans, buffer counts, and serial and concurrent timings with reproducible fixtures.
- Replace per-symbol chunk reads with scoped exact queries and stream keyword candidates without embeddings.
- Compute repository summary totals in SQL without transferring all file rows.

## M6 Batch 3 — Durable jobs and recovery

- Persist ingestion and audit work before returning from the API and run it in a separate worker.
- Add atomic claims, expiring leases, bounded retries, queue admission, and fenced snapshot and audit publication.
- Stream committed progress from any API instance and reconnect the browser to the current run state.
- Add PostgreSQL schema revision 2 and mark unfinished legacy callback runs for resubmission.

## M6 Batch 2 — Performance and resource limits

- Add reproducible ingestion, retrieval, repository detail, dependency graph, and change-impact benchmarks.
- Batch symbol reads, stream bounded exact semantic ranking, and enforce ingestion budgets before publication.
- Show the candidate-budget refusal in code search and preserve the option to retry in exact mode.
- Label limited graph previews, stream graph rows in partitions, and load omitted files within the overview snapshot.
- Capture phase timing, process CPU time, and memory sampler gaps for ingestion diagnostics.

## M6 Batch 1 — PostgreSQL storage

- Add PostgreSQL schema revision 1 and a disposable PostgreSQL 16 CI job for native vector, legacy upgrade, and publication tests.
- Record embedding provider, model, and dimension. Keep deterministic vectors separate from Gemini and leave legacy provenance unknown until reindex.

## M5 — Indexed commit comparison and change impact

- Index a full Git commit SHA and compare two completed snapshots. Report file status, rename similarity, real changed ranges, and symbol changes backed by matching indexed source.
- Trace direct and transitive consumers separately in both snapshots, preserve precise call-site evidence, and flag cases where only module-level evidence or bounded traversal is available.
- Add a Change Impact workspace with changed-file filters, a path view in the existing graph, and source navigation to the snapshot and line cited.
- Explain selected comparisons in chat with validated change and dependency citations and an offline evidence summary.
- Verify the production workflow against two pinned Flask commits and two pinned Ky commits. See [M5 release validation](M5_RELEASE_VALIDATION.md).
- Flag omitted detail when source or traversal budgets are reached. Keep path-focused explanations tied to Git ranges from the relevant snapshot and file.
- Resolve Python absolute imports using complete module paths. Historical rename evidence no longer depends on which matching filename is scanned first.

## M4 — Release validation

- Declare SQLAlchemy's asyncio extra so clean installations include the async engine's `greenlet` dependency.
- Refit the dependency graph after filtering and wrap dense file groups into columns so source links remain clickable.
- Add a repeatable live-browser smoke suite for public Python and TypeScript repositories and record local results and infrastructure gaps in [M4 release validation](M4_RELEASE_VALIDATION.md).

## M4 — Audit coverage and review

- Report source coverage, syntax errors, and rule failures. Preserve findings from incomplete scans and withhold health scores.
- Keep the original detector source alongside static graph context. Make Gemini advice opt-in and label it only when returned.
- Filter and paginate findings in the API. Resume audit progress from persisted run state and add frontend build, type, and browser checks to CI.

## M4 — Indexed source navigation

- Open exact indexed source from graph nodes, search results, chat citations, and audit findings. Source windows preserve physical line numbers and show the producing commit.
- Validate chat citation locations against retrieved code ranges. Reject invalid coordinates and ambiguous paths.

## M4 — Graph contracts and ECMAScript imports

- Display source paths and line ranges from the graph API. Fix path search and file filtering, and clear stale dependency details when selecting another symbol.
- Resolve relative ES imports for JavaScript, TypeScript, and TSX, including aliases, namespace bindings, and local default exports. Re-ingest to rebuild existing graphs.

## M4 — Ingestion retries and snapshot publication

- Publish a complete index in one transaction. Failed attempts preserve earlier source and audit evidence, and the same commit can be re-indexed independently.
- Resume ingestion progress from persisted state, including jobs that finished before the browser subscribed.

## M4 — Repository chat sessions

- Start with a clean chat when switching repositories. Retry a rejected stale session once with a fresh session and display other API failures.

## M4 — Snapshot and resource scoping

- Read indexed data and dispatch audits against completed snapshots. Show ingestion progress separately in repository detail.
- Validate repository membership for explicit audit, symbol, and chat-session lookups. Keep symbol dependency results within the same snapshot. See ADR-028.

## Sprint 2 — Security engine hardening
- Central redaction + rule-failure reporting in the registry (ADR-026).
- Logical-line scanning for multi-line calls (ADR-027).
- SEC-010: function name no longer counts as auth evidence; auth markers tightened.
- Pattern-based rules relabelled `STATIC_RULE`; Node cookie pattern fixed.
- Crashed rules are counted in the audit summary (`security_rule_errors`).
- 54 new tests: positive/negative fixtures for every rule.

## Sprint 1 — Audit foundation
- `file_contents` table; ingestion persists original source (ADR-023).
- `symbols.metadata_json`; Python parser extracts `route` / `http_method` (ADR-024).
- Audit worker analyses original source, re-parses for real call references, batches DB reads, groups symbols once.
- Tests: route extraction, persistence, exact line numbers, no duplicates, reachability, SEC-010, missing-source failure.

## Sprint 0 — Baseline
- CI workflow (pytest on push/PR).
- CORS: explicit allow-list via `CORS_ORIGINS` (ADR-025) + regression test.
