# RepoLens project learning guide

Follow the source links while studying each flow. The architecture document includes proposed work, and the ADRs explain the decisions made along the way.

## M1 · Repository ingestion

- **Purpose and use case** — Index a known checkout so a developer can inspect an unfamiliar codebase without running its application.
- **Flow and data** — The ingest endpoint records a repository, version, and run. The worker shallow-clones the branch, reads the commit, filters source candidates, persists file records and content, invokes the code-intelligence stages, and publishes progress events. The browser consumes those events through an EventSource. Follow [`ingest_repository`](../apps/api/app/api/v1/repositories.py), [`run_ingestion_pipeline`](../services/worker/ingestion_worker.py), and [`scan_repository_files`](../packages/code_intel/file_filter.py).
- **Implementation and trade-offs** — File hashes capture content identity, and a version groups the derived records. FastAPI background tasks and a process-local subscriber map keep local setup small. The broker has no durable replay, and worker retries and publication remain areas of M4 work.
- **Interview question** — Why store runs separately from versions? A run describes the work and its progress. A version links the evidence produced for a particular checkout.

## M2 · Tree-sitter and dependency graphs

- **Purpose and use case** — Find a symbol's definition and use the dependency graph to explore where the symbol is called.
- **Flow and data** — The parser registry maps extensions to Tree-sitter grammars. AST traversal creates normalized symbols and raw call and import references. The graph builder indexes symbols by qualified name, file, short name, and class methods, then resolves references and emits edges. The worker persists edges and the graph API serves them to React Flow. Trace [`ParserRegistry`](../packages/code_intel/parsers/registry.py), [`PythonTreeSitterParser.parse`](../packages/code_intel/parsers/python_parser.py), [`TypeScriptTreeSitterParser.parse`](../packages/code_intel/parsers/typescript_parser.py), and [`DependencyGraphBuilder.resolve_dependencies`](../packages/code_intel/graph/builder.py).
- **Implementation and trade-offs** — A qualified name combines the file path and lexical scope. For JavaScript and TypeScript, Tree-sitter import bindings identify the module and the local name. Resolution normalizes relative paths and checks the target file for the named or aliased declaration. Package aliases, barrel re-exports, and dynamic receivers remain unresolved. The React Flow view uses the API's `file_path` and `line_range` for file grouping, filtering, and source positions. [Graph UI](../apps/web/components/DependencyGraph.tsx) · [ADR-030](ARCHITECTURE_DECISIONS.md#adr-030-resolve-javascript-and-typescript-calls-through-local-imports)
- **Interview question** — Why resolve edges in a second pass? Once symbols from all files are indexed, a call can link to a declaration discovered later in the scan.

## M3 · Chunking, embeddings, and hybrid retrieval

- **Purpose and use case** — Search by an identifier, a file path, or a description such as “where do we load configuration?”
- **Flow and data** — `ASTAwareChunker.chunk_file` cuts source at symbol ranges and collects module-scope gaps. Large symbols use overlapping line windows. The embedding provider formats text for indexing, and vectors and source ranges are stored on `CodeChunk`. Search prepares a query vector and runs the configured retrieval signals. [Chunker](../packages/code_intel/chunking/chunker.py) · [Provider](../packages/code_intel/embeddings/provider.py) · [Database models](../packages/db/models.py)
- **Algorithms and trade-offs** — The keyword and symbol signals use string matching, and the semantic signal ranks cosine similarity in Python. Weighted reciprocal rank fusion adds `weight / (60 + rank)` per signal for each chunk ID. Ranking by position combines signals with different score scales. The deterministic hash provider makes offline tests repeatable. The current provider labels do not distinguish every fallback, and full candidate scans limit scale. [Exact matching](../packages/code_intel/retrieval/exact_matcher.py) · [Semantic ranking](../packages/code_intel/retrieval/semantic_search.py) · [Fusion](../packages/code_intel/retrieval/hybrid_engine.py)
- **Interview question** — Why blend exact and semantic retrieval? Exact matching preserves known symbol names, while semantic ranking gives a natural-language query a way to surface similarly described code.

### RAG and citations

- **Purpose and use case** — Help a developer follow a code path from a natural-language question to inspectable source.
- **Flow and data** — `CodebaseRAGService.chat` retrieves chunks with one-hop graph summaries, fences repository text in the prompt, and calls Gemini or generates an offline template response. The citation validator looks up files and line ranges, and the service persists messages, retrieval metadata, and citations. [RAG service](../packages/code_intel/rag/service.py) · [Graph context](../packages/code_intel/retrieval/context_expansion.py) · [Prompt builder](../packages/code_intel/rag/prompt_builder.py) · [Citation validator](../packages/code_intel/rag/citation_validator.py)
- **Trade-off and interview question** — What can a validated citation prove today? It identifies an exact indexed path and a valid line interval within a retrieved chunk. Whether the cited code supports a particular claim requires additional validation. If validation fails, the retrieved chunks remain visible as retrieval context.

### Repository chat lifecycle

- **Flow and data** — The workspace keys the chat component by repository ID, so a repository switch resets its transcript, draft, and session ID. Unmounting cancels the browser request. Within one repository, a session-specific 404 clears the stale ID and retries the same message once with no session ID. An unrelated failure or a failed retry stays visible. [Workspace](../apps/web/app/page.tsx) · [Chat UI](../apps/web/components/ChatAssistant.tsx) · [Browser regressions](../apps/web/tests/chat-sessions.spec.ts)
- **Interview question** — Why is that retry safe? The backend checks repository membership before retrieval and persistence. A session-specific rejection means the original message was not processed. A network or provider failure carries no such guarantee, so the client surfaces the error.

## M4 · Security, quality, and reviewable evidence

### Audit pipeline and graph reachability

- **Purpose and use case** — Review potential security and maintainability issues in a repository with source locations and context.
- **Flow and data** — `run_audit_pipeline` loads stored source in batches, reparses supported files, runs registered rules and quality checks, and uses the stored dependency graph to enrich findings. The registry redacts reported evidence and records rule exceptions. Findings and health scores are persisted for the dashboard. [Audit worker](../services/worker/audit_worker.py) · [Registry](../packages/code_intel/security/registry.py) · [Dashboard](../apps/web/components/SecurityAuditDashboard.tsx)
- **Algorithms and trade-offs** — Quality analysis includes syntax-based complexity, nesting, fan-in and fan-out, and Tarjan's strongly connected components for file-level cycles. Security reachability reverse-traverses call edges with a depth cap from a finding's containing symbol to a recognized entrypoint. Pattern matches and call reachability provide evidence for review, while data-flow analysis would be needed to establish where an input travels. [Complexity](../packages/code_intel/quality/complexity.py) · [Coupling](../packages/code_intel/quality/coupling.py) · [Graph reachability](../packages/code_intel/security/graph_analyzer.py)
- **Interview question** — Why scan stored source alongside chunks? Chunks add headers and can overlap. Stored source provides the indexed file's line coordinates for reproducible evidence.
- **Coverage and provenance** — The worker counts indexed files, scanned source, parser coverage, syntax errors, and rule failures. Missing source, syntax errors, and failed rules withhold health scores while preserving findings. Reverse traversal adds an entrypoint path to detector evidence without changing its severity. AI remediation is optional and only labeled when a response was received. SQL filters run before pagination, with a stable ID tie-breaker to avoid duplicate or missing rows across pages. [Worker](../services/worker/audit_worker.py) · [Audit API](../apps/api/app/api/v1/repositories.py) · [ADR-032](ARCHITECTURE_DECISIONS.md#adr-032-report-audit-coverage-and-evidence-provenance)
- **Interview question** — Why report both scan coverage and detection provenance? Coverage tells a reviewer how much was inspected. Provenance tells them whether a result came from a rule, syntax, or graph evidence and helps them decide how to verify it.

### Completed snapshots and resource scoping

- **Purpose and use case** — Keep the previous successful index available while another attempt is running or after it fails. Keep explicitly requested evidence linked to the repository named in the request.
- **Flow and data** — A shared version query filters on repository and completion status before ordering by processing time. An independent analysis-run query provides progress in repository detail. Explicit lookup paths join through the version or use a repository foreign key on the record. Neighbor edges use a subquery of symbols from the selected snapshot. [Snapshot query](../packages/db/snapshots.py) · [Repository routes](../apps/api/app/api/v1/repositories.py) · [ADR-028](ARCHITECTURE_DECISIONS.md#adr-028-completed-snapshots-and-repository-scoped-resource-lookups)
- **Trade-off and interview question** — Why put the filter into SQL? The predicate enforces the same rule at retrieval time and allows the database to limit the result before loading it. The current rule applies to the repository as a whole, with no branch-specific published pointer.

### Ingestion retry and publication

- **Flow and data** — Each submission creates a new draft snapshot. The worker atomically claims its queued run, resolves the Git commit, builds the analysis records in memory, and writes them with the completed state in one transaction. On failure it rolls back and records the terminal error separately. An SSE client reads the current database state before following live updates. [Worker](../services/worker/ingestion_worker.py) · [Snapshot migration](../packages/db/snapshot_migration.py) · [ADR-029](ARCHITECTURE_DECISIONS.md#adr-029-publish-independent-repository-snapshots-atomically)
- **Trade-off and interview question** — Why keep multiple snapshots at one commit? New parser or indexing behavior can change the evidence derived from the same Git content. A snapshot identifies one analysis, so findings remain linked to their original records. Independent snapshots consume additional storage, and staging consumes working memory.

### Indexed source navigation

- **Flow and data** — Graph, search, chat, and audit views pass the snapshot ID and exact path and range to the inspector. A repository-scoped API reads a bounded source excerpt from `file_contents`. The inspector shows the producing commit and highlights the requested lines. [Source viewer](../apps/web/components/SourceExcerpt.tsx) · [API](../apps/api/app/api/v1/repositories.py) · [ADR-031](ARCHITECTURE_DECISIONS.md#adr-031-pin-source-navigation-to-the-producing-snapshot)
- **Interview question** — Why open stored source? An audit is about a specific indexed revision. Reading a moving branch or a formatted retrieval chunk would make the evidence harder to reproduce.

### Live release validation

- **Flow and data** — Chrome runs the production Next.js UI against Uvicorn, using public Git clones and disposable SQLite. The smoke suite checks persisted progress, cross-file edges, graph and audit source links, and retry after a missing branch. [Live smoke suite](../apps/web/tests/m4-release.live.ts) · [Run record](M4_RELEASE_VALIDATION.md)
- **Interview question** — What did a representative repository reveal that the small graph fixture missed? Flask's full graph had more than 1,600 nodes. Filtering moved the selected file's nodes while the viewport still covered the old layout. Waiting for measured nodes before fitting the filtered graph restores clickability, and wrapping dense file groups keeps the filtered view usable. [Graph view](../apps/web/components/DependencyGraph.tsx)

## M5 · Change impact analysis

- **Purpose** — Explain where a Git change can propagate and give a reviewer a short list of source locations to inspect.
- **Flow** — Select two completed snapshots, fetch their actual commit objects, classify files with Git, compare text lines, and match edits to definitions only where source agrees. Then walk inbound edges separately on each side and persist the report. [Git comparison](../packages/code_intel/impact/git_diff.py) · [Impact engine](../packages/code_intel/impact/analysis.py)
- **Algorithms and trade-offs** — A bounded sequence matcher compares physical lines. Multi-source breadth-first search handles cycles with a visited set and retains one shortest path. Risk weights depth, recognized routes, and recorded exports. File-only candidates have lower priority. A branch change, unsupported file, or incomplete graph can limit what RepoLens can establish.
- **Interview question** — Why walk the base graph for deletions? A removed function has no target node, but prior callers are evidence of what depended on it. Keeping old paths linked to the base snapshot makes that evidence reproducible.

### Inspecting paths and asking about a change

- **Purpose and use case** — A reviewer can prioritize a public definition change, follow callers to an HTTP handler, and inspect the original call site even after the function was removed.
- **Flow and data** — Select two completed snapshots in [the workspace](../apps/web/components/ImpactWorkspace.tsx). The report provides Git ranges and consumer paths. Each path has a changed root, ordered caller steps, and call-site locations. The [existing graph](../apps/web/components/DependencyGraph.tsx) uses the version and path IDs to show the recorded edges. Evidence buttons send the file, snapshot, and line range to the indexed source viewer. A range without matching indexed source is shown as Git-only.
- **Grounding** — [Impact explanation](../packages/code_intel/impact/explanation.py) selects the active path or ranks recorded paths by query terms, route evidence, and priority. It stores short-lived evidence IDs in a request-local lookup. Only validated locations become citations, and the model sees code and report facts in untrusted blocks. Missing or invalid output falls back to the stored graph facts and Git changes.
- **Trade-offs** — A source link proves the cited lines exist in the relevant snapshot. Reviewing whether a model claim follows from those lines still matters. The selected path is one shortest recorded static path, and runtime wiring can add consumers the index cannot see.
- **Interview questions** — Why include both a changed line and a call site in an answer? The changed line establishes the edit, and the call site shows the recorded connection. Why pass the version to the graph and source viewer? Symbol IDs and line numbers refer to the exact indexed tree used to build the path.
- **Verification** — The live suite compares pinned Flask and Ky commit pairs through the real worker and production browser. The [validation record](M5_RELEASE_VALIDATION.md) covers budgets, observed timings, and the deferred PostgreSQL gate.
- **Release edge cases** — A pure rename can produce a historical module-level path with no edited lines. Its focused answer uses the definition and call site. A file or depth budget can hide details while leaving the Git counts intact. The traversal checks for unvisited callers at the depth boundary before flagging that omission.
- **Cross-platform graph regression** — Linux CI exposed an upstream Python import assumption. A caller file named `uses_old_module.py` could be selected as the module `old_module` by a substring match. The [graph builder](../packages/code_intel/graph/builder.py) now tries exact file and package paths first and requires a unique complete suffix for source-root imports. Existing snapshots need re-indexing to recompute those edges.

## M6 · Readiness audit

- **What to study first** — Follow schema startup, atomic publication, and semantic ranking. These flows show where the existing SQLite evidence ends and where PostgreSQL and fault-injection tests are needed. [Database session](../packages/db/session.py) · [Ingestion worker](../services/worker/ingestion_worker.py) · [Semantic search](../packages/code_intel/retrieval/semantic_search.py)
- **Interview question** — Why validate the database before choosing a queue or adding an index? Queue claims and publication depend on transactional behavior. An index only helps when the stored type and query shape actually let the engine use it. The [M6 audit and roadmap](M6_READINESS.md) separates verified behavior from future validation targets.

### AI reliability and retrieval evaluation

- **Embeddings and dimensions** — An embedding is a list of numbers representing an input. Cosine similarity compares directions, and it only has meaning when query and document vectors came from the same provider, model and dimensionality. Reindex replaces the collection together to keep those identities consistent.
- **Quality metrics** — Recall@3 measures how many labeled relevant items occurred in the first three results. Precision@3 measures how many of the three positions contained relevant items. Reciprocal rank is one divided by the rank of the first relevant item. Mean reciprocal rank averages that number across queries. [Evaluation fixture](../benchmarks/retrieval_eval.py)
- **Provider failure** — A timeout and a rejected API key need different handling. Retry the temporary failure within a budget. Configuration and authentication failures need correction. A local evidence summary carries its own provenance.
- **Grounded generation** — The server verifies snapshot and line coordinates, sends numbered choices, and renders only accepted evidence. Repository text remains untrusted even when it sits inside a verified file. [ADR-040](ARCHITECTURE_DECISIONS.md#adr-040-render-answers-from-validated-evidence-selections)

### PostgreSQL storage and migration

- **Flow** — Provision pgvector, then run schema initialization. PostgreSQL serializes initializers with a transaction-scoped advisory lock. Revision 1 converts recognized legacy vectors in place, verifies their dimensions, and records the revision in the same transaction. SQLite continues storing JSON text. [Migration](../packages/db/postgres_migration.py) · [Database session](../packages/db/session.py)
- **Correctness boundary** — Two vectors can share dimensions and model labels while coming from incompatible providers. New snapshot and chunk metadata identify the actual embedding space. Legacy snapshots retain their source and graph and require reindexing for semantic search. A hosted embedding failure leaves existing records intact. [Provider](../packages/code_intel/embeddings/provider.py) · [Semantic retrieval](../packages/code_intel/retrieval/semantic_search.py)
- **Interview question** — Why pause two workers before publication? A separate PostgreSQL transaction must still see the old completed index while both have uncommitted evidence. The test then lets one publish and makes the other fail, proving the reader sees the expected state on both sides of the transaction boundary. [Integration tests](../tests/test_postgres_storage.py)

### Measuring and bounding work

- **N+1 queries** — Loading every file and then requesting its symbols one file at a time adds a database round trip for each file. The batch reads all symbols for the selected snapshot, groups them by file ID, and keeps files that have no symbols in the response. [Repository API](../apps/api/app/api/v1/repositories.py)
- **Top-k and memory** — SQL chooses the eligible candidates. The ranker reads a batch at a time, computes the same cosine measure, and holds only the best requested results in a heap. It then loads those results' source. An over-budget request asks for a narrower scope. Code search displays that refusal and can retry in exact mode. [Semantic search](../packages/code_intel/retrieval/semantic_search.py) · [Search UI](../apps/web/components/CodeSearch.tsx)
- **Streaming in batches** — SQLAlchemy can fetch a batch of rows through a single async driver transition. The graph still checks the JSON size of each item before including it. This limits how much application data is held at once and avoids a transition for each returned row. [Graph API](../apps/api/app/api/v1/repositories.py)
- **Partial graph and atomic ingestion** — A graph is a preview a user can narrow. A published index is evidence intended to be complete, so exceeding the ingestion budget fails the job and preserves the previous snapshot. [ADR-037](ARCHITECTURE_DECISIONS.md#adr-037-bound-ingestion-and-make-read-budgets-visible)
- **Reading p50 and p95** — p50 is the median request time. A higher p95 shows slower requests hidden by an average. Compare these with SQL statement count, response bytes, and memory, and note which parts were measured with SQLite or Chrome. [Benchmark record](M6_PERFORMANCE.md)
- **Interview question** — How did you diagnose a 53-minute result that you could only reproduce in under a minute? The raw wall-clock sample crossed a logged system standby interval. Fresh runs captured process CPU time, timestamps per stage, and gaps in the memory sampler. Keep the original sample, document the interruption, and compare uninterrupted runs separately. [Capacity investigation](M6_PERFORMANCE.md#the-5000-file-boundary)

### Durable jobs and recovery

- **Durable queue** — The API stores the request and a run together in a transaction. A job stays in the database while no worker is running. A bounded number of active jobs can wait or execute. [Enqueue routes](../apps/api/app/api/v1/repositories.py)
- **Atomic claim and lease** — A worker takes a due job by changing its owner token and deadline in one transaction. An atomic change prevents two processes from becoming the current owner of one job. PostgreSQL can skip locked candidates. SQLite serializes writes. The worker renews its deadline periodically. A different worker can claim the job after that deadline if renewal stops. [Claim and renewal](../packages/db/jobs.py)
- **At-least-once execution and idempotent publication** — A crash can cause repeated cloning, parsing, or provider work. Before publishing, the worker checks its current token and locks the row through commit. Artifacts, terminal state, and queue removal succeed together or roll back together. A stale worker can do redundant computation without changing the result. [Ingestion publication](../services/worker/ingestion_worker.py) · [Audit publication](../services/worker/audit_worker.py)
- **Retry policy** — Expired attempts can be restarted. Selected transient failures wait briefly before retrying. The number of attempts is saved with the job, so restarting the worker does not reset the budget. A failed or oversized run leaves earlier snapshots readable. [Worker runner](../services/worker/runner.py)
- **Cross-instance progress** — A laptop can submit through one API instance, lose its connection, then reconnect to another instance and immediately see the latest committed state. The API streams state changes instead of storing a message per update. [Process restart test](../tests/test_durable_jobs.py)
- **Interview question** — Why are a deadline and owner token both necessary? The deadline permits recovery when a worker disappears. A new token distinguishes the current owner from a stale process that resumes after the deadline.

### PostgreSQL query plans and retrieval

- **Indexes and selectivity** — A B-tree helps when a predicate selects a small part of a table. When a query reads most of the rows, PostgreSQL may choose to scan the table. A fast indexed lookup repeated a thousand times can still dominate a request.
- **Reading a plan** — `EXPLAIN ANALYZE` runs the query and reports actual rows and timings. `BUFFERS` shows shared pages accessed. Compare plan time with request time to account for round trips, driver decoding, application ranking, and serialization. [Benchmark](../benchmarks/postgres_queries.py)
- **Projection and top-k** — Projection sends only selected columns. Keyword search reads text and IDs and keeps a small heap of the best scores. It then hydrates only winners with source locations. Exact search joins and limits in SQL. [ADR-039](ARCHITECTURE_DECISIONS.md#adr-039-project-and-bound-lexical-retrieval)
- **Connection pools** — A pool reuses connections and queues additional borrowers when its slots are occupied. A worker publication and a long query can hold different slots at the same time. The connection returns when its transaction ends. [PostgreSQL concurrency tests](../tests/test_postgres_storage.py)
- **Vector indexes** — An exact cosine query evaluates the eligible vectors. An approximate index searches a subset and can trade recall for speed. Native vector storage alone supplies neither an index nor an approximation. [Measurement record](M6_READINESS.md#batch-4-postgresql-query-scalability)
