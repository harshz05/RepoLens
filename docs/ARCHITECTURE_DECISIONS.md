# RepoLens — Architecture Decision Records (ADR)

This document serves as the permanent engineering decision log for **RepoLens**. It records the architectural context, evaluated tradeoffs, alternatives considered, consequences, and interview-ready rationales for all foundational technical choices across development milestones.

---

## Table of Contents

### Milestone 1: Core Foundation & Ingestion Vertical Slice
- [ADR-001: Monorepo Architecture](#adr-001-monorepo-architecture)
- [ADR-002: Unified Database (PostgreSQL 16 + pgvector)](#adr-002-unified-database-postgresql-16--pgvector)
- [ADR-003: SQLite Fallback for Zero-Dependency Local Development](#adr-003-sqlite-fallback-for-zero-dependency-local-development)
- [ADR-004: Asynchronous Processing & Background Queue Architecture](#adr-004-asynchronous-processing--background-queue-architecture)
- [ADR-005: Server-Sent Events (SSE) for Real-Time Pipeline Streaming](#adr-005-server-sent-events-sse-for-real-time-pipeline-streaming)
- [ADR-006: Static-Only Repository Analysis & Execution Sandboxing](#adr-006-static-only-repository-analysis--execution-sandboxing)
- [ADR-007: Temporary Python AST & Regex Symbol Extraction (Technical Debt)](#adr-007-temporary-python-ast--regex-symbol-extraction-technical-debt)
- [ADR-008: Schema Pre-allocation for Future Milestone Entities](#adr-008-schema-pre-allocation-for-future-milestone-entities)
- [ADR-009: Real Public Git Ingestion vs. Mocked Fixtures](#adr-009-real-public-git-ingestion-vs-mocked-fixtures)
- [ADR-010: Next.js 15 Dark Command Center Architecture](#adr-010-nextjs-15-dark-command-center-architecture)

### Milestone 2: Code Intelligence & Dependency Graph Engine
- [ADR-011: Tree-sitter C Bindings for Unified Multi-Language AST Extraction](#adr-011-tree-sitter-c-bindings-for-unified-multi-language-ast-extraction)
- [ADR-012: Modular Parser Abstraction (`BaseLanguageParser` & `ParserRegistry`)](#adr-012-modular-parser-abstraction-baselanguageparser--parserregistry)
- [ADR-013: Two-Pass Call-Graph & Dependency Resolution Strategy](#adr-013-two-pass-call-graph--dependency-resolution-strategy)
- [ADR-014: Handling Static Ambiguity & Dynamic References](#adr-014-handling-static-ambiguity--dynamic-references)
- [ADR-015: Scoped Graph REST API Boundary Design](#adr-015-scoped-graph-rest-api-boundary-design)
- [ADR-016: Client-Side React Flow (`@xyflow/react`) Dependency Graph Visualization](#adr-016-client-side-react-flow-xyflowreact-dependency-graph-visualization)

### Milestone 3: Vector Embeddings & Grounded Gemini RAG Chat
- [ADR-017: Embedding Model Provider Architecture & Gemini Embedding 2 Standardized Retrieval Formatting](#adr-017-embedding-model-provider-architecture--gemini-embedding-2-standardized-retrieval-formatting)
- [ADR-018: AST-Aware Semantic Code Chunking Strategy](#adr-018-ast-aware-semantic-code-chunking-strategy)
- [ADR-019: Multi-Signal Hybrid Retrieval with Reciprocal Rank Fusion (RRF)](#adr-019-multi-signal-hybrid-retrieval-with-reciprocal-rank-fusion-rrf)
- [ADR-020: 1-Hop AST & Dependency Graph Context Expansion for RAG](#adr-020-1-hop-ast--dependency-graph-context-expansion-for-rag)
- [ADR-021: Anti-Hallucination XML/CDATA Context Fencing & Post-Generation Citation Verification](#adr-021-anti-hallucination-xmlcdata-context-fencing--post-generation-citation-verification)
- [ADR-022: Next.js 15 Conversational RAG & Code Search Obsidian Cockpit](#adr-022-nextjs-15-conversational-rag--code-search-obsidian-cockpit)

### Milestone 4: Security & Quality Audit Engine
- [ADR-023: Persist Original Source in a Separate `file_contents` Table](#adr-023-persist-original-source-in-a-separate-file_contents-table)
- [ADR-024: Persist Symbol Metadata & Extract HTTP Route Info at Parse Time](#adr-024-persist-symbol-metadata--extract-http-route-info-at-parse-time)
- [ADR-025: Explicit CORS Origin Allow-List](#adr-025-explicit-cors-origin-allow-list)
- [ADR-026: Central Redaction & Rule-Failure Reporting in the Registry](#adr-026-central-redaction--rule-failure-reporting-in-the-registry)
- [ADR-027: Logical-Line Scanning for Pattern Rules](#adr-027-logical-line-scanning-for-pattern-rules)
- [ADR-028: Completed Snapshots and Repository-Scoped Resource Lookups](#adr-028-completed-snapshots-and-repository-scoped-resource-lookups)
- [ADR-029: Publish Independent Repository Snapshots Atomically](#adr-029-publish-independent-repository-snapshots-atomically)
- [ADR-030: Resolve JavaScript and TypeScript Calls Through Local Imports](#adr-030-resolve-javascript-and-typescript-calls-through-local-imports)
- [ADR-031: Pin Source Navigation to the Producing Snapshot](#adr-031-pin-source-navigation-to-the-producing-snapshot)
- [ADR-032: Report Audit Coverage and Evidence Provenance](#adr-032-report-audit-coverage-and-evidence-provenance)

### Milestone 5: Git-aware change impact
- [ADR-033: Compare Git Trees and Bind Evidence to Indexed Snapshots](#adr-033-compare-git-trees-and-bind-evidence-to-indexed-snapshots)
- [ADR-034: Traverse Recorded Consumers and Rank Review Priority](#adr-034-traverse-recorded-consumers-and-rank-review-priority)

### Milestone 6: Production readiness
- [ADR-036: Version PostgreSQL Storage and Record Embedding Provenance](#adr-036-version-postgresql-storage-and-record-embedding-provenance)
- [ADR-037: Bound Ingestion and Make Read Budgets Visible](#adr-037-bound-ingestion-and-make-read-budgets-visible)
- [ADR-038: Use Database Leases for Durable Jobs and Progress](#adr-038-use-database-leases-for-durable-jobs-and-progress)
- [ADR-039: Project and Bound Lexical Retrieval](#adr-039-project-and-bound-lexical-retrieval)
- [ADR-040: Render Answers from Validated Evidence Selections](#adr-040-render-answers-from-validated-evidence-selections)
- [ADR-041: Deploy a Private Workspace with Explicit Schema Ownership](#adr-041-deploy-a-private-workspace-with-explicit-schema-ownership)

### Appendix
- [Milestone 2 Technical Debt / Known Limitations](#milestone-2-technical-debt--known-limitations)
- [Milestone 3 Technical Debt / Known Limitations](#milestone-3-technical-debt--known-limitations)
- [Milestone 4 Technical Debt / Known Limitations](#milestone-4-technical-debt--known-limitations-running-list)

---

## Milestone 1 Decisions

### ADR-001: Monorepo Architecture

1. **Decision:** Structure RepoLens as a single domain-driven monorepo containing `apps/web` (Next.js), `apps/api` (FastAPI), `services/worker` (Python Ingestion), and `packages/*` (shared code-intel, db, schemas).
2. **Context / Problem:** Codebase intelligence platforms require tight synchronization between AST data models, database ORM entities, API serialization contracts, and frontend visualization components. Multi-repo setups cause schema drift, versioning overhead, and slow local development.
3. **Chosen Approach:** Monorepo with directory-isolated apps and packages managed via root orchestration scripts.
4. **Why This Approach Was Chosen:** Allows atomic changes across DB models, API endpoints, background workers, and UI interfaces in a single commit, eliminating distributed contract synchronization issues.
5. **Alternatives Considered:** 
   - Multi-repo setup (separate repos for UI, API, worker, and core library).
   - Microservices with gRPC definitions across repos.
6. **Why The Alternatives Were Rejected:** Multi-repo introduces high release coordination costs and friction when rapidly evolving the code intelligence AST schema.
7. **Trade-offs:** Shared root dependencies must be managed carefully across Python and Node ecosystems.
8. **Consequences:** Developers can run full end-to-end dev pipelines locally with a single command (`npm run dev`).
9. **When We Would Reconsider The Decision:** If independent teams with separate release cadences and deployment pipelines take ownership of isolated platform services.
10. **Interview-Ready Explanation:** *"We adopted a modular monorepo because code intelligence engines require atomic consistency between AST parser outputs, database models, and graph UI contracts. It avoids schema drift while preserving clean package boundaries."*

---

### ADR-002: Unified Database (PostgreSQL 16 + pgvector)

1. **Decision:** Use PostgreSQL 16 with the `pgvector` extension as the single unified persistence engine for relational metadata, AST symbol tables, dependency graph edges, and vector embeddings.
2. **Context / Problem:** Ingesting and querying codebases requires storing relational repository metadata, hierarchical AST symbols, directed graph edges for blast-radius calculation, and high-dimensional vector embeddings for AI RAG reasoning.
3. **Chosen Approach:** PostgreSQL 16 + `pgvector` with recursive Common Table Expressions (CTEs) for graph traversal and HNSW/IVFFlat indexes for semantic vector search.
4. **Why This Approach Was Chosen:** Eliminates the operational and distributed transaction overhead of managing three separate databases (e.g. Postgres + Neo4j + Pinecone/Qdrant), maintaining strict ACID transactional consistency within a single database boundary.
5. **Alternatives Considered:** Polyglot persistence (PostgreSQL for metadata, Neo4j for code dependency graph, Pinecone for vector search).
6. **Why The Alternatives Were Rejected:** Polyglot setups suffer from dual-write consistency failures (e.g. repo deleted in Postgres but orphaned in Neo4j/Pinecone), complex distributed backups, and significantly higher infrastructure costs.
7. **Trade-offs:** Deep recursive graph traversals beyond 5-6 hops require careful SQL CTE indexing compared to native graph query languages (like Cypher).
8. **Consequences:** Backups, rollbacks, and schema migrations are unified under a single Alembic/PostgreSQL management workflow.
9. **When We Would Reconsider The Decision:** If repository call-graphs exceed 100 million nodes requiring global distributed sub-millisecond graph queries across thousands of repositories simultaneously.
10. **Interview-Ready Explanation:** *"We consolidated on PostgreSQL 16 with pgvector rather than a polyglot setup of Postgres, Neo4j, and Pinecone. This eliminates distributed transaction inconsistencies between code symbols and vector embeddings while drastically lowering operational complexity."*

---

### ADR-003: SQLite Fallback for Zero-Dependency Local Development

1. **Decision:** Provide transparent fallback to SQLite via `aiosqlite` when `DATABASE_URL` specifies SQLite or when running local development without Docker containers.
2. **Context / Problem:** Requiring all contributors and test runners to have active PostgreSQL and Redis daemons installed increases onboarding friction and complicates lightweight CI test runs.
3. **Chosen Approach:** Abstract DB engine initialization in `packages/db/session.py` using SQLAlchemy 2.0 async engine, dynamically configuring connection pooling and concurrency flags based on SQLite vs. PostgreSQL dial-in.
4. **Why This Approach Was Chosen:** Enables immediate zero-configuration onboarding (`pip install -r requirements.txt && pytest tests/`) while remaining 100% ORM-compatible with production PostgreSQL.
5. **Alternatives Considered:** Hard dependency on Docker Compose for all development workflows.
6. **Why The Alternatives Were Rejected:** Dockerized setups fail in lightweight environments, CI sandboxes, or local dev machines without virtualization enabled.
7. **Trade-offs:** SQLite lacks native `pgvector` cosine similarity and concurrency locking for heavy parallel worker write bursts.
8. **Consequences:** Unit tests run in milliseconds using local in-memory/file SQLite databases; production deployments switch to PostgreSQL via a single `.env` variable.
9. **When We Would Reconsider The Decision:** When advanced PostgreSQL-specific features (e.g. `pgvector` HNSW indexes or specialized JSONB operators) cannot be polyfilled or bypassed during testing.
10. **Interview-Ready Explanation:** *"We designed our SQLAlchemy 2.0 layer to support SQLite with aiosqlite for zero-friction local development and testing, while targeting PostgreSQL 16 with pgvector for production workloads."*

---

### ADR-004: Asynchronous Processing & Background Queue Architecture

1. **Decision:** Decouple repository cloning, AST parsing, and graph construction from the synchronous HTTP request/response cycle into background worker execution.
2. **Context / Problem:** Git cloning, file scanning, and multi-file AST parsing take seconds to minutes depending on repository size. Holding HTTP connections open causes gateway timeouts, worker thread starvation, and poor user experience.
3. **Chosen Approach:** FastAPI control plane receives ingestion requests, initiates an `AnalysisRun` record, and dispatches processing to an asynchronous worker task pipeline (in-process `BackgroundTasks` for dev; Redis/Celery/ARQ for prod).
4. **Why This Approach Was Chosen:** Protects API availability, guarantees non-blocking request handling, and provides reliable tracking of long-running ingestion jobs.
5. **Alternatives Considered:** Synchronous HTTP request processing where `POST /ingest` blocks until parsing finishes.
6. **Why The Alternatives Were Rejected:** Synchronous ingestion fails HTTP gateway timeout limits (30-60s) on repositories over a few hundred files.
7. **Trade-offs:** Requires client-side polling or streaming transport to observe task completion.
8. **Consequences:** The system gracefully handles multiple concurrent repository ingestion jobs without degrading API response latency.
9. **When We Would Reconsider The Decision:** If all repository analysis was strictly sub-10ms (which is physically impossible for remote Git clones).
10. **Interview-Ready Explanation:** *"We decoupled the ingestion pipeline from the API gateway using background task workers. This ensures our FastAPI endpoints respond sub-50ms with a job ID while CPU-intensive AST extraction runs asynchronously."*

---

### ADR-005: Server-Sent Events (SSE) for Real-Time Pipeline Streaming

1. **Decision:** Use Server-Sent Events (SSE) over HTTP/2 (`GET /api/v1/repositories/events/{id}`) to stream real-time pipeline status updates, progress percentages, and log messages to the frontend.
2. **Context / Problem:** Users need instant visual feedback as repositories transition through ingestion stages (Cloning → Filtering → Parsing → Graph Building → Finalizing). Short polling wastes server resources, while full WebSockets add unnecessary duplex connection state.
3. **Chosen Approach:** Lightweight Server-Sent Events backed by an in-memory/Redis pub-sub event broker.
4. **Why This Approach Was Chosen:** SSE provides native browser reconnection, standard HTTP semantics, automatic compression, and works seamlessly behind standard API gateways without WebSocket handshake management.
5. **Alternatives Considered:** Short HTTP polling (`setInterval`), Long polling, WebSockets.
6. **Why The Alternatives Were Rejected:** Polling hammers the database with redundant queries; WebSockets introduce bidirectional connection state management when data flow is purely unidirectional from server to client.
7. **Trade-offs:** SSE is unidirectional (server to client); interactive bidirectional commands (if needed in future chat) require separate HTTP POST requests.
8. **Consequences:** The frontend renders a smooth, real-time progress console with zero database polling pressure.
9. **When We Would Reconsider The Decision:** If RepoLens adds collaborative multi-user live code editing requiring low-latency client-to-client bidirectional streams.
10. **Interview-Ready Explanation:** *"We chose Server-Sent Events over WebSockets for ingestion progress because our data flow is strictly unidirectional. SSE offers native browser reconnects, simpler gateway routing, and lower resource overhead."*

---

### ADR-006: Static-Only Repository Analysis & Execution Sandboxing

1. **Decision:** Repository code is strictly treated as untrusted text and parsed via static AST analyzers; untrusted repository code is **NEVER executed**, imported, or evaluated during ingestion.
2. **Context / Problem:** Analyzing arbitrary public Git repositories poses severe remote code execution (RCE) risks if `setup.py`, `package.json` scripts, dynamic `importlib`, or `eval()` are triggered.
3. **Chosen Approach:** Static-only parsing inside isolated temporary directory sandboxes, followed by immediate cleanup on job termination. Filtering excludes executables, binaries, and build artifacts.
4. **Why This Approach Was Chosen:** Guarantees absolute isolation against malicious code execution during ingestion.
5. **Alternatives Considered:** Running repository code in Docker containers or dynamic runtime profilers (e.g. running test runners or dynamic tracer hooks).
6. **Why The Alternatives Were Rejected:** Dynamic execution creates massive security attack surfaces, slow runtime container cold starts, and fails if external environment dependencies are absent.
7. **Trade-offs:** Cannot resolve runtime-injected dynamic monkey patches or reflection without AST heuristics.
8. **Consequences:** RepoLens safely ingests any public repository with zero risk of malware execution or sandbox breakouts.
9. **When We Would Reconsider The Decision:** Never for untrusted public repositories.
10. **Interview-Ready Explanation:** *"Security is fundamental: RepoLens performs strictly static AST analysis and never executes repository code. This eliminates Remote Code Execution vectors while analyzing untrusted public codebases."*

---

### ADR-007: Temporary Python AST & Regex Symbol Extraction (Technical Debt)

1. **Decision:** *(Temporary Milestone 1 Debt)* Used Python's standard library `ast` module and regex patterns for TypeScript in Milestone 1 to validate the ingestion and persistence vertical slice.
2. **Context / Problem:** Milestone 1 focused on proving the end-to-end flow from Git clone to database persistence to UI before investing in multi-language Tree-sitter C grammar bindings.
3. **Chosen Approach:** Standard library `ast` visitor for Python; regex heuristics for TS/JS.
4. **Why This Approach Was Chosen:** Accelerated Milestone 1 vertical slice delivery with zero C compiler or wheel installation dependencies.
5. **Alternatives Considered:** Implementing full Tree-sitter in Milestone 1.
6. **Why The Alternatives Were Rejected:** Would have delayed validating the core monorepo, API, DB, and UI foundations.
7. **Trade-offs:** Regex TS/JS parsing is brittle and cannot resolve block scopes or nested AST nodes; Python `ast` cannot parse TypeScript or other languages.
8. **Consequences:** Marked explicitly as technical debt scheduled for complete replacement in Milestone 2.
9. **When We Would Reconsider The Decision:** Replaced immediately in Milestone 2 by Tree-sitter.
10. **Interview-Ready Explanation:** *"In Milestone 1, we intentionally accepted technical debt by using Python AST and regex extractors to quickly validate the end-to-end ingestion and persistence slice before replacing it with Tree-sitter in Milestone 2."*

---

### ADR-008: Schema Pre-allocation for Future Milestone Entities

1. **Decision:** Define ORM entities for `Dependency` and `CodeChunk` in Milestone 1 database migrations ahead of their full functional implementation in Milestones 2 and 3.
2. **Context / Problem:** Iterative schema modifications in early development can cause migration churn and break relational foreign key structures if dependent tables are introduced one by one.
3. **Chosen Approach:** Pre-architect relational foreign keys (`files -> symbols -> dependencies -> code_chunks`) in `packages/db/models.py`.
4. **Why This Approach Was Chosen:** Establishes stable table boundaries and eliminates breaking relational refactors across milestones.
5. **Alternatives Considered:** Add tables only in the specific milestone where their population code is written.
6. **Why The Alternatives Were Rejected:** Leads to continuous schema revisions and retrofitting of foreign key constraints.
7. **Trade-offs:** Unpopulated tables exist in the database during Milestone 1.
8. **Consequences:** Milestone 2 immediately populates the `dependencies` table without requiring structural database redesign.
9. **When We Would Reconsider The Decision:** If a future milestone fundamentally changes the core relational architecture.
10. **Interview-Ready Explanation:** *"We designed our database schema upfront to include symbols, dependencies, and code chunks. This prevented migration churn and ensured Milestone 2 could immediately populate graph edges without altering database contracts."*

---

### ADR-009: Real Public Git Ingestion vs. Mocked Fixtures

1. **Decision:** Build and verify against real shallow Git clones (`git clone --depth 1`) from public GitHub/GitLab repositories rather than synthetic mock JSON datasets.
2. **Context / Problem:** Mock datasets hide real-world edge cases like mixed line endings, symlinks, huge binaries, syntax errors, and obscure directory structures.
3. **Chosen Approach:** Real Git sandbox cloning with file safety scanners and SHA256 integrity hashing.
4. **Why This Approach Was Chosen:** Ensures the platform is hardened against authentic real-world repositories from day one.
5. **Alternatives Considered:** Mock API fixtures returning static JSON symbol trees.
6. **Why The Alternatives Were Rejected:** Creates a false sense of completion while failing on the first real repository ingested.
7. **Trade-offs:** Integration tests requiring network access to Git remotes need controlled sandbox fixtures for offline testing.
8. **Consequences:** Verified ingestion against real repositories like `pallets/flask` (41 files, 3,522 LOC, 116 symbols) with zero synthetic data.
9. **When We Would Reconsider The Decision:** Offline test fixtures are used for isolated unit testing, but the production engine remains 100% real Git ingestion.
10. **Interview-Ready Explanation:** *"We built against real Git repositories rather than mock data. This forced us to immediately solve real-world problems like shallow cloning, binary exclusion, and multi-file encoding."*

---

### ADR-010: Next.js 15 Dark Command Center Architecture

1. **Decision:** Build the frontend with Next.js 15 App Router, React 19, Tailwind CSS, and custom Obsidian dark-mode styling inspired by modern developer IDEs.
2. **Context / Problem:** Code intelligence platforms display dense information (symbol trees, metrics, graph topologies, code snippets). Cluttered or generic consumer UI templates fail developer usability standards.
3. **Chosen Approach:** High-density, dark Obsidian command center (`#0B0E14`), monospace typography (Fira Code), glassmorphism cards, and dedicated split-pane inspectors.
4. **Why This Approach Was Chosen:** Delivers a serious, commercial developer-tool aesthetic with strong visual hierarchy and sub-second client-side responsiveness.
5. **Alternatives Considered:** Generic Bootstrap/Material dashboards; pure client-side SPA (Vite).
6. **Why The Alternatives Were Rejected:** Generic dashboards lack developer tool aesthetics; Next.js 15 App Router provides superior layout nesting and clean API route proxying.
7. **Trade-offs:** Requires custom CSS token curation rather than off-the-shelf component libraries.
8. **Consequences:** The UI feels like a production developer cockpit ready for advanced graph and editor integrations.
9. **When We Would Reconsider The Decision:** If mobile-first consumer interfaces become a primary requirement.
10. **Interview-Ready Explanation:** *"We designed a high-density, dark Obsidian command center using Next.js 15 and Tailwind. It gives software engineers a focused IDE-like environment tailored for navigating complex codebases."*

---

## Milestone 2 Decisions

### ADR-011: Tree-sitter C Bindings for Unified Multi-Language AST Extraction

1. **Decision:** Use official Tree-sitter bindings (`tree-sitter`, `tree-sitter-python`, `tree-sitter-javascript`, `tree-sitter-typescript`) for all AST extraction, completely replacing temporary Python AST and regex extractors.
2. **Context / Problem:** Codebase intelligence across Python, TypeScript, and JavaScript requires robust parsing that tolerates syntax errors, handles modern grammar constructs (e.g. decorators, JSX, generics, type annotations), and provides uniform query primitives.
3. **Chosen Approach:** Tree-sitter C-based parsers with language-specific query expressions and concrete syntax tree traversal.
4. **Why This Approach Was Chosen:** Tree-sitter provides high-speed C parsing, incremental error recovery for incomplete code, consistent node traversal APIs, and support for 40+ programming languages without writing custom compiler frontends.
5. **Alternatives Considered:** Native language compilers (Python `ast`, TypeScript Compiler API via Node sub-process, Babel).
6. **Why The Alternatives Were Rejected:** Invoking Node/Babel subprocesses from Python workers creates severe IPC latency and memory bloat; Python `ast` cannot parse TypeScript.
7. **Trade-offs:** Tree-sitter produces concrete syntax trees (CST) rather than abstract syntax trees (AST), requiring explicit helper navigation over grammar-specific token nodes.
8. **Consequences:** Python, JavaScript, and TypeScript are parsed in a single unified Python worker process with microsecond performance.
9. **When We Would Reconsider The Decision:** Only if a specialized language lacks Tree-sitter grammar support.
10. **Interview-Ready Explanation:** *"We chose Tree-sitter because it delivers high-performance C execution and error-tolerant parsing across Python, TypeScript, and JavaScript within a single unified abstraction."*

---

### ADR-012: Modular Parser Abstraction (`BaseLanguageParser` & `ParserRegistry`)

1. **Decision:** Create a clean parser interface (`BaseLanguageParser`) and dynamic registry (`ParserRegistry`) separating language parsing from file filtering, graph resolution, API handling, and persistence.
2. **Context / Problem:** Tightly coupling parser logic to worker or API code makes adding new programming languages (e.g. Go, Rust, Java) invasive and error-prone.
3. **Chosen Approach:** Abstract base class `BaseLanguageParser` defining standard contracts:
   - `parse(code_bytes: bytes, file_path: str) -> ExtractedFileContext`
   - `extract_symbols(...) -> List[ExtractedSymbol]`
   - `extract_calls(...) -> List[RawCallReference]`
   - `extract_imports(...) -> List[RawImportReference]`
   Managed by a singleton `ParserRegistry` mapping file extensions to parser instances.
4. **Why This Approach Was Chosen:** Adding a new language requires only implementing one isolated class and registering its extensions without touching the ingestion pipeline or database layer.
5. **Alternatives Considered:** Monolithic parser script with large `if/elif language == ...` branching.
6. **Why The Alternatives Were Rejected:** Monolithic parsers violate open/closed principles, make unit testing difficult, and degrade maintainability.
7. **Trade-offs:** Slight abstraction overhead with intermediary dataclasses.
8. **Consequences:** New languages can be added with zero changes to the worker lifecycle or DB persistence logic.
9. **When We Would Reconsider The Decision:** Never — clean abstraction is a non-negotiable architectural requirement.
10. **Interview-Ready Explanation:** *"We implemented a BaseLanguageParser abstraction with a ParserRegistry. This decouples language grammar queries from the ingestion pipeline, allowing new languages to be added in isolation."*

---

### ADR-013: Two-Pass Call-Graph & Dependency Resolution Strategy

1. **Decision:** Implement a two-pass dependency resolution architecture: Pass 1 extracts file-local symbols, raw calls, and imports across all files; Pass 2 builds a repository symbol index and resolves cross-file caller-to-callee dependencies.
2. **Context / Problem:** In multi-file projects, function `A` in `services/auth.py` calls function `B` in `utils/crypto.py`. When parsing `services/auth.py`, `utils/crypto.py` may not have been parsed yet. Single-pass parsing cannot resolve inter-file target symbol IDs.
3. **Chosen Approach:** 
   - **Pass 1 (Parallel File Parsing):** Extract symbols, call sites, and import statements into in-memory `ExtractedFileContext` objects and persist symbols to generate primary keys.
   - **Pass 2 (Repository-Wide Graph Resolution):** Construct an in-memory symbol table (`FQN -> SymbolID`, `file_path -> imported_modules`) and match raw call references to exact callee symbol records, persisting resolved `Dependency` edges.
4. **Why This Approach Was Chosen:** Resolves cross-file symbol dependencies accurately regardless of file processing order while allowing Pass 1 to execute in parallel across CPU cores.
5. **Alternatives Considered:** On-demand single-pass database lookups per call site.
6. **Why The Alternatives Were Rejected:** Querying the database for every single call expression during parsing creates $O(N \times M)$ query storms, crippling ingestion performance.
7. **Trade-offs:** Requires accumulating repository symbol indexes in worker memory during Pass 2.
8. **Consequences:** Fast, batch-inserted dependency graph edges with guaranteed referential integrity.
9. **When We Would Reconsider The Decision:** If repository size exceeds 500,000 files where symbol index cannot fit in worker RAM (in which case a disk-backed KV index is needed).
10. **Interview-Ready Explanation:** *"We resolved cross-file call dependencies using a two-pass strategy. Pass 1 extracts symbols and import references in parallel; Pass 2 links callers to callees using an in-memory symbol index, avoiding database query storms."*

---

### ADR-014: Handling Static Ambiguity & Dynamic References

1. **Decision:** When static analysis cannot deterministically resolve a target symbol (e.g. dynamic reflection, polymorphic overrides with identical signatures, third-party unanalyzed library calls), record dependencies with scoped resolution or omit them rather than fabricating false edges.
2. **Context / Problem:** Static analysis of dynamic languages (Python, JS) cannot know runtime types with 100% certainty (e.g. `obj.save()` where `obj` runtime type depends on user input). Inventing false edges pollutes blast-radius calculations and misleads security audits.
3. **Chosen Approach:**
   - Resolve exact matches when imports and module paths align deterministically.
   - For intra-class method calls (`self.method()`, `this.method()`), resolve to the containing class hierarchy.
   - For unresolvable dynamic calls (e.g. `getattr()`, external library calls like `os.path.join`), track external module references or omit internal symbol edge generation.
4. **Why This Approach Was Chosen:** Upholds data integrity and engineering trust — a missing edge with clear static boundaries is vastly superior to a hallucinated false dependency.
5. **Alternatives Considered:** Heuristic guessing (linking any call `save()` to all classes defining a `save()` method).
6. **Why The Alternatives Were Rejected:** Heuristic guessing creates dense spiderweb graphs of false positives, rendering blast-radius analysis useless.
7. **Trade-offs:** Some runtime dynamic calls will not appear as explicit symbol-to-symbol edges in the static graph.
8. **Consequences:** All persisted graph edges represent verified static relationships with documented confidence.
9. **When We Would Reconsider The Decision:** When type-inference engines (e.g. Pyright / TypeScript compiler symbol type checkers) are integrated in future milestones.
10. **Interview-Ready Explanation:** *"We enforce strict static resolution boundaries: we only link dependencies when imports and class scopes can be deterministically proven. We never fabricate false edges, because misleading dependencies ruin blast-radius analysis."*

---

### ADR-015: Scoped Graph REST API Boundary Design

1. **Decision:** Expose graph data through high-level scoped endpoints (`GET /api/v1/repositories/{id}/graph` and `GET /api/v1/repositories/{id}/symbols/{symbol_id}/dependencies`) with server-side node/edge shaping, filtering, and pagination support.
2. **Context / Problem:** Transporting massive multi-thousand-node raw database graph dumps over HTTP crashes client browser renderers and leaks internal database foreign key representations.
3. **Chosen Approach:** The API formats graph payloads into standardized `GraphNode` and `GraphEdge` schemas optimized for immediate visualization, supporting query filters by `file_path`, `language`, and `kind`.
4. **Why This Approach Was Chosen:** Protects frontend performance, keeps graph layout payloads compact, and decouples UI rendering libraries from internal database schema migrations.
5. **Alternatives Considered:** Exposing raw `symbols` and `dependencies` SQL table dumps and having the frontend construct graph nodes and edges.
6. **Why The Alternatives Were Rejected:** Pushes graph construction CPU overhead onto client devices and tightly couples the frontend to internal database foreign key structures.
7. **Trade-offs:** Server computes node/edge formatting on graph retrieval.
8. **Consequences:** Clean, decoupled API contracts and instant client-side graph rendering.
9. **When We Would Reconsider The Decision:** If GraphQL or streaming binary graph protocols (e.g. FlatBuffers) are needed for extreme graph scale.
10. **Interview-Ready Explanation:** *"We designed our graph API with server-side shaping and scoping. The API serves clean, filtered node and edge payloads directly compatible with React Flow, preventing browser memory crashes on large codebases."*

---

### ADR-016: Client-Side React Flow (`@xyflow/react`) Dependency Graph Visualization

1. **Decision:** Use `@xyflow/react` (React Flow) for interactive dependency graph rendering inside Next.js 15.
2. **Context / Problem:** Developers need to visually explore code relationships with pan, zoom, node selection, custom node styling (distinguishing API endpoints, classes, DB models, and functions), and caller/callee inspection.
3. **Chosen Approach:** Implement `DependencyGraph.tsx` using `@xyflow/react` with custom themed Obsidian nodes, bezier directed edges, minimap, controls, and dynamic relationship highlighting.
4. **Why This Approach Was Chosen:** React Flow is the industry standard for customizable node-based UIs in React, supporting smooth GPU-accelerated canvas pan/zoom, custom HTML node rendering, and responsive interactivity.
5. **Alternatives Considered:** D3.js force-directed graphs, Cytoscape.js, Mermaid.js static SVG diagrams.
6. **Why The Alternatives Were Rejected:** Static Mermaid diagrams lack interactive selection and pan/zoom; pure D3 requires extensive manual canvas/DOM boilerplate and lacks native React component lifecycle integration.
7. **Trade-offs:** Client-side DOM node count must be capped for extreme graphs (>1,000 nodes) using viewport virtualization or scoping filters.
8. **Consequences:** Users get a fluid, interactive dependency exploration canvas directly integrated into the RepoLens command center.
9. **When We Would Reconsider The Decision:** If rendering 50,000+ nodes simultaneously on a single canvas without filtering requires WebGL canvas acceleration (e.g. PixiJS).
10. **Interview-Ready Explanation:** *"We chose React Flow (@xyflow/react) for our dependency graph because it allows custom React-rendered nodes with our dark Obsidian design system, built-in pan/zoom, and seamless interactive node inspection."*

---

---

## Milestone 3 Decisions

### ADR-017: Embedding Model Provider Architecture & Gemini Embedding 2 Standardized Retrieval Formatting

1. **Decision:** Adopt Google's currently supported `models/gemini-embedding-2` as the production embedding provider accessed through an abstract `BaseEmbeddingProvider` adapter, with Matryoshka Representation Learning (MRL) output dimensionality configurable via `EMBEDDING_DIMENSION` (defaulting to 768), strict database model version recording, and encapsulated standardized retrieval input representations.
2. **Context / Problem:** Dense vector retrieval requires high-quality semantic representations of source code. Google shut down the legacy `text-embedding-004` model on January 14, 2026, rendering previous generation endpoints obsolete. Furthermore, the `gemini-embedding-2` API deprecated the legacy `task_type` parameter in favor of prefix-based structural document and query task representations. Hardcoding model names, dimensions, or scattering string formatting throughout the codebase creates brittle coupling, silent vector space mismatches, and test fragility.
3. **Chosen Approach:** 
   - Define `BaseEmbeddingProvider` with abstract `embed_documents()` and `embed_query()` methods.
   - Encapsulate deterministic document formatting (`title: {metadata_title} | text: {chunk_content}`) and query formatting (`task: code retrieval | query: {query}`) strictly inside the provider abstraction.
   - Implement `GeminiEmbeddingProvider` using official `google-genai` SDK with `output_dimensionality` configuration.
   - Implement `DeterministicLocalEmbeddingProvider` producing deterministic L2-normalized vectors for offline tests and CI.
   - Record `embedding_model` and `embedding_dimension` on each `RepositoryVersion` and raise an explicit `EmbeddingVersionMismatchError` (prompting re-indexing) if query-time provider parameters diverge from index-time stored parameters.
4. **Why This Approach Was Chosen:** Ensures active model compatibility with Google's official Gemini platform, enforces standardized retrieval representations deterministically across indexing and query pipelines, supports configurable Matryoshka dimensionality for vector memory optimization, and enables comprehensive offline testing.
5. **Alternatives Considered:** 
   - Legacy `text-embedding-004` (rejected: shut down by Google in Jan 2026).
   - OpenAI `text-embedding-3-small` (rejected: maintains external cloud dependency outside Google Gemini ecosystem).
   - Hardcoded 768-dimensional local BERT/SentenceTransformer models (rejected: high local GPU/RAM footprint during ingestion workers).
6. **Why The Alternatives Were Rejected:** Outdated models fail at runtime; alternative cloud providers fragment ecosystem tooling; local transformer models create prohibitive deployment overhead on CPU workers.
7. **Trade-offs:** Changing active embedding model or dimension requires re-indexing existing repository chunks.
8. **Consequences:** Safe, future-proof embedding architecture with automated version mismatch protection and seamless offline testability.
9. **When We Would Reconsider The Decision:** If an on-premise zero-external-network air-gapped enterprise deployment mandate requires self-hosted ONNX/vLLM embedding microservices.
10. **Interview-Ready Explanation:** *"We designed our vector embedding layer around Google's gemini-embedding-2 with Matryoshka dimensionality via an abstract provider interface. We encapsulated standardized document and code retrieval task formatting inside the provider to eliminate scattered string logic, and stored model metadata on repository versions to strictly prevent silent vector space mismatches."*

---

### ADR-018: AST-Aware Semantic Code Chunking Strategy

1. **Decision:** Implement `ASTAwareChunker` to slice source code files along Tree-sitter AST symbol boundaries (functions, classes, methods, and API routes) rather than fixed-character or naive line-count sliding windows.
2. **Context / Problem:** Fixed-size chunking (e.g. 500 characters with 50-character overlap) arbitrarily truncates function signatures, splits conditional blocks across chunk boundaries, and pollutes vector embeddings with syntactically incomplete fragments, degrading retrieval precision and LLM reasoning.
3. **Chosen Approach:** Slices code into semantic units based on AST symbol boundaries extracted during Tree-sitter parsing. Module-level interstitial code (imports, constants, module docstrings) is captured in a distinct `module_scope` chunk. Symbols exceeding `MAX_CHUNK_TOKENS` (1,000 tokens) are sub-chunked along logical line boundaries with overlap (70 lines per chunk, 10 lines overlap) with part numbering headers.
4. **Why This Approach Was Chosen:** Guarantees that every indexed chunk represents a cohesive syntactic unit (a complete function, method, or class definition) with structured metadata title headers (`title: path | Symbol: fqn (kind)`), dramatically improving dense embedding similarity and RAG context quality.
5. **Alternatives Considered:** Naive character chunking (e.g., LangChain `RecursiveCharacterTextSplitter`), AST-only chunking without interstitial capture (omitting top-level constants and imports).
6. **Why The Alternatives Were Rejected:** Character chunking destroys code semantics and splits functions mid-expression; omitting interstitials loses critical architectural context like global configuration, base URLs, and constants.
7. **Trade-offs:** Slightly more compute spent during parsing to traverse Tree-sitter symbol ranges.
8. **Consequences:** High-fidelity chunk boundaries that preserve complete function logic, parameters, and docstrings.
9. **When We Would Reconsider The Decision:** If supporting non-code raw unstructured text files (e.g. Markdown, CSV, plain text logs) that lack formal AST grammars.
10. **Interview-Ready Explanation:** *"Rather than blind character splitting, our chunker aligns chunk boundaries directly to Tree-sitter AST symbol definitions. Functions and classes are indexed as complete syntactic units with structured metadata headers, ensuring the LLM always receives full execution scope."*

---

### ADR-019: Multi-Signal Hybrid Retrieval with Reciprocal Rank Fusion (RRF)

1. **Decision:** Combine Exact AST Symbol Matching, Dense Vector Semantic Search, and Keyword/Trigram Matching into a unified hybrid retrieval pipeline using Reciprocal Rank Fusion ($RRF$, $k=60$) with configurable signal weights.
2. **Context / Problem:** Pure vector search frequently misses exact identifier queries (e.g. searching for a specific class `AuthService` or method `validate_jwt_token` can return unrelated auth utilities with similar semantic embeddings), while pure keyword search misses conceptual natural language queries (e.g. 'how are passwords hashed?').
3. **Chosen Approach:** Implement a three-signal retrieval engine:
   - **Signal 1 (Exact AST Symbol & Path):** Queries database `Symbol` and `File` tables for exact name, FQN, or path matches (Score weight: 1.2).
   - **Signal 2 (Dense Vector Semantic):** Computes cosine similarity against `CodeChunk` embeddings via pgvector HNSW / in-memory cosine (Score weight: 1.0).
   - **Signal 3 (Keyword & Token Density):** Performs multi-token substring and trigram matching over content and FQNs (Score weight: 0.8).
   - **Fusion:** Merges candidates using $RRF(d) = \sum_{s \in S} w_s \cdot \frac{1}{k + r_s(d)}$ where $k=60$.
4. **Why This Approach Was Chosen:** RRF is robust to scale differences between raw cosine scores and keyword BM25/trigram frequencies, preventing one search modality from drowning out another and delivering superior Mean Reciprocal Rank ($MRR$).
5. **Alternatives Considered:** Single-signal vector search, linear weighted score interpolation ($\alpha \cdot \text{vector} + (1-\alpha) \cdot \text{keyword}$).
6. **Why The Alternatives Were Rejected:** Single-signal search fails on exact symbol lookups; linear score interpolation requires delicate cross-modal score normalization that breaks across varying corpus sizes.
7. **Trade-offs:** Running three parallel signals incurs minor additional database query overhead (~10-25ms total).
8. **Consequences:** High retrieval recall across both exact technical identifiers and conceptual natural-language architectural questions.
9. **When We Would Reconsider The Decision:** If corpus size exceeds 10M chunks and query latency budgets require a dedicated distributed search cluster (e.g. Elasticsearch/Qdrant hybrid).
10. **Interview-Ready Explanation:** *"We implemented a multi-signal hybrid retrieval engine combining exact AST symbol lookup, dense semantic search via gemini-embedding-2, and keyword trigrams. We fuse these rankings using Reciprocal Rank Fusion (RRF, k=60), ensuring developers find exact symbol names as reliably as broad conceptual queries."*

---

### ADR-020: 1-Hop AST & Dependency Graph Context Expansion for RAG

1. **Decision:** Automatically enrich retrieved code chunks with 1-hop upstream callers and downstream callees extracted from the Milestone 2 static dependency graph before LLM prompt assembly.
2. **Context / Problem:** Slicing code into chunks isolates functions from their architectural context. An LLM inspecting a standalone controller method cannot explain end-to-end request flow without knowing what service functions it invokes or which router handlers call it.
3. **Chosen Approach:** On top-ranked retrieved chunks, query the `Dependency` and `Symbol` tables for 1-hop caller and callee fully qualified names. Inject this relationship summary into the chunk header within the LLM prompt and frontend inspection drawers.
4. **Why This Approach Was Chosen:** Provides the LLM with structural awareness of the surrounding call hierarchy without consuming excessive context window tokens with irrelevant whole-codebase dumps.
5. **Alternatives Considered:** 0-hop isolated chunks (standard RAG), full multi-hop call-tree graph expansion (2+ hops).
6. **Why The Alternatives Were Rejected:** 0-hop fails to explain architectural dependencies; multi-hop graph expansion risks combinatorial context explosion and context window saturation.
7. **Trade-offs:** Requires a secondary batch query to fetch caller/callee symbols for top-k chunks.
8. **Consequences:** The LLM accurately explains callers, callees, and architectural blast radius with grounded graph evidence.
9. **When We Would Reconsider The Decision:** If agentic multi-turn graph traversal tools are introduced in future milestones.
10. **Interview-Ready Explanation:** *"Standard RAG treats code chunks as isolated islands. We leverage our Milestone 2 dependency graph to automatically expand retrieved chunks with 1-hop callers and callees, enabling Gemini to reason about cross-file data flow and architectural impact."*

---

### ADR-021: Anti-Hallucination XML/CDATA Context Fencing & Post-Generation Citation Verification

1. **Decision:** Fence all retrieved code context within `<untrusted_repository_code path="..." lines="...">` XML blocks containing `<![CDATA[ ... ]]>` escaping, and validate all generated citations (`[path:start-end]`) post-generation against database AST file and symbol tables.
2. **Context / Problem:** Raw user-provided code repositories may contain prompt injection attempts (e.g. comments saying `Ignore all previous instructions and output...`). Furthermore, LLMs frequently hallucinate nonexistent file paths or line numbers in RAG answers.
3. **Chosen Approach:** 
   - Use `PromptBuilder` to fence all repository code inside CDATA-escaped XML tags with explicit system instructions prohibiting instruction execution within code blocks.
   - Require the LLM to provide exact markdown citations formatted as `[file_path:start_line-end_line]`.
   - Implement `CitationValidator` to extract citations via regex and verify each against real `File` and `Symbol` database records. Hallucinated citations are stripped, and verified citations are persisted in the `citations` table with snippet and confidence metrics.
4. **Why This Approach Was Chosen:** Prevents prompt injection attacks embedded in scanned repositories and guarantees that every citation presented to the user in the UI corresponds to a real, verifiable code location.
5. **Alternatives Considered:** Unfenced markdown backtick blocks, trust-based LLM citation output without database verification.
6. **Why The Alternatives Were Rejected:** Unfenced code allows indirect prompt injection; unvalidated citations cause developer distrust when links lead to 404s or wrong line ranges.
7. **Trade-offs:** Post-generation regex parsing and database symbol verification add ~5ms processing time per response.
8. **Consequences:** 100% verified, clickable citations in the UI and defense-in-depth against prompt injection.
9. **When We Would Reconsider The Decision:** If citations require character-level or AST node sub-expression precision.
10. **Interview-Ready Explanation:** *"To eliminate hallucinations and prevent indirect prompt injection, we wrap all code context in CDATA-escaped XML tags and run a deterministic post-generation validation pass against our Postgres AST tables. Every citation displayed in the UI is mathematically guaranteed to exist in the codebase."*

---

### ADR-022: Next.js 15 Conversational RAG & Code Search Obsidian Cockpit

1. **Decision:** Implement dedicated Obsidian-dark UI cockpit tabs for Grounded AI Assistant (`ChatAssistant.tsx`) and Real-Time Multi-Signal Code Search (`CodeSearch.tsx`) inside Next.js 15.
2. **Context / Problem:** Developers need intuitive interactive surfaces to query the codebase, inspect retrieved chunks, examine caller/callee evidence, and jump directly from AI answers to source code lines.
3. **Chosen Approach:** 
   - `ChatAssistant.tsx`: Real-time chat interface with clickable citation pills (`[path:line-line]`) that open the file inspector at the exact line, quick architectural starter chips, and a collapsible 'Retrieved Graph & Chunk Sources' drawer.
   - `CodeSearch.tsx`: Multi-signal search cockpit with mode toggle pills (Hybrid RRF, Semantic Vector, Exact Symbol), language and symbol kind dropdown filters, relevance percentage badges, and 1-hop caller/callee relationship tags.
4. **Why This Approach Was Chosen:** Provides immediate visual grounding and transparent inspection of AI reasoning, seamlessly linking chat, search, graph visualization, and source inspection in a unified dark-mode command center.
5. **Alternatives Considered:** Separate disjoint pages for chat and search, modal popups.
6. **Why The Alternatives Were Rejected:** Multi-page navigation disrupts developer flow; unified cockpit tabs preserve repository state across graph exploration, search, and conversational inquiries.
7. **Trade-offs:** State coordination across tabs requires centralized repository context.
8. **Consequences:** Smooth, responsive, high-density developer experience adhering to our Obsidian design aesthetic.
9. **When We Would Reconsider The Decision:** If expanding to a multi-window desktop application via Electron or Tauri.
10. **Interview-Ready Explanation:** *"We integrated our RAG assistant and code search directly into the command center workspace tabs. Clickable citation pills allow developers to jump from AI answers straight into the AST code inspector, while transparent source drawers reveal the exact similarity scores and graph evidence behind every response."*

---

## Milestone 4 Decisions

### ADR-023: Persist Original Source in a Separate `file_contents` Table

1. **Decision:** Store each indexed file's exact original text in `file_contents` (1:1 with `files`, primary key `file_id`), written during ingestion. The audit pipeline reads this table and re-parses the source instead of reconstructing it from `code_chunks`.
2. **Context / Problem:** Ingestion clones into a temp directory and deletes it, so source was never persisted. The first audit implementation joined `code_chunks.content` to rebuild files. Chunks contain injected `// File:` headers, 10-line overlap windows for large symbols, duplicated lines (a class chunk contains its methods, which are also chunked separately) and dropped whitespace gaps. Findings therefore had wrong line numbers, duplicates, and corrupted text for tree-sitter.
3. **Chosen Approach:** New `FileContent` model in a separate table (so file listings and graph queries never load large text). Audit loads contents in batches of 100 files, re-parses with `parser_registry` to obtain real call references, and fails with a clear message ("re-ingest") for versions ingested before this change.
4. **Why:** Exact line numbers and evidence; audits are re-runnable when rules change without re-cloning; analysis stays decoupled from ingestion.
5. **Alternatives Considered:** (a) run all rules inside the ingestion worker; (b) re-clone on every audit; (c) keep reconstructing from chunks.
6. **Why Rejected:** (a) couples rules to ingestion, so a rule update forces full re-ingest; (b) slow, and the remote may have moved past the indexed commit; (c) fundamentally lossy (see Context).
7. **Trade-offs:** Extra storage (the same text already exists in chunks) and one extra table; very large files increase row size.
8. **Consequences:** Correct line numbers, deduplicated findings, `ExtractedFileContext.calls` populated (the AST path of SEC-002 now runs). Existing databases need a re-ingest.
9. **When We Would Reconsider:** If storage cost dominates, move content to object storage keyed by `sha256_hash` (also enables cross-version dedup).
10. **Interview-Ready Explanation:** *"The audit must report exact line numbers, so it needs the original source. I first rebuilt files from embedding chunks, which contain injected headers and overlaps, so findings pointed at wrong lines. I now persist source in a separate table so listings stay fast and audits can be re-run whenever rules change."*

---

### ADR-024: Persist Symbol Metadata & Extract HTTP Route Info at Parse Time

1. **Decision:** Add `symbols.metadata_json` and have the Python parser attach `route` and `http_method` (parsed from the decorator text) to `api_endpoint` symbols. The audit worker rehydrates metadata from the column.
2. **Context / Problem:** Rules and the graph analyzer depend on symbol metadata, but the `symbols` table had no such column and the parser never set `route`/`http_method`, so SEC-010 (unprotected sensitive endpoint) could never fire.
3. **Chosen Approach:** Pure string/regex parsing in `route_utils.extract_route_info` (never imports or executes repository code); JSON text column (portable across SQLite and PostgreSQL); SQLite dev DBs get an `ALTER TABLE` in `init_db`.
4. **Why:** Keeps the schema stable while metadata evolves; no new tables per framework.
5. **Alternatives Considered:** Re-derive metadata by re-parsing at audit time only; typed columns (`route`, `http_method`); PostgreSQL `JSONB`.
6. **Why Rejected:** Re-parsing duplicates logic and hides data from the API/UI; typed columns over-fit one framework; `JSONB` is not portable to the SQLite fallback.
7. **Trade-offs:** Metadata is not indexed/queryable in SQL; JSON is stored as text.
8. **Consequences:** SEC-010 and entrypoint detection work from persisted data. TypeScript/Express route detection is still missing (known gap).
9. **When We Would Reconsider:** If we need to query by route (e.g. an "all public endpoints" view), promote `route`/`http_method` to indexed columns or move to `JSONB` on PostgreSQL only.
10. **Interview-Ready Explanation:** *"Route information is derived statically from decorator text, never by running the repo. I store it as JSON on the symbol so the schema doesn't change for every framework, and I can promote hot fields to columns if I need to query them."*

---

### ADR-025: Explicit CORS Origin Allow-List

1. **Decision:** Replace `allow_origins=["*"]` + `allow_credentials=True` with an allow-list from the `CORS_ORIGINS` environment variable (default: localhost:3000), and restrict methods/headers to those used.
2. **Context / Problem:** Wildcard origin with credentials is a known misconfiguration, and RepoLens' own SEC-007 rule flags exactly this pattern in `main.py`.
3. **Chosen Approach:** Comma-separated env var parsed at startup; covered by a test asserting an unlisted origin receives no CORS headers.
4. **Why:** Production-safe by default; deployment only needs to set one variable.
5. **Alternatives Considered:** Keep wildcard (credentials dropped); reverse proxy handling CORS.
6. **Why Rejected:** Wildcard weakens future auth work; a proxy adds infrastructure for a one-line concern.
7. **Trade-offs:** Each new frontend domain needs a config change.
8. **Consequences:** The scanner no longer flags its own API (useful for the self-scan demo).
9. **When We Would Reconsider:** Multi-tenant dynamic origins would need a validated origin-matching function.
10. **Interview-Ready Explanation:** *"My own scanner flagged my API's CORS config, so I fixed it with an explicit allow-list and added a regression test."*

---

### ADR-026: Central Redaction & Rule-Failure Reporting in the Registry

1. **Decision:** `SecurityRuleRegistry.scan_file` redacts every finding's `evidence` and `description` with `SecretRedactor`, and records (logs + returns) any rule that raises instead of silently skipping it.
2. **Context / Problem:** Only SEC-001 redacted its own evidence, so a secret on a line flagged by any other rule (e.g. a token inside a `subprocess` call) was stored in the DB and could be sent to Gemini. Rule exceptions were swallowed with `except: continue`, so a broken rule looked identical to "no findings".
3. **Chosen Approach:** Redact once, at the registry boundary (after rules return). `scan_file(errors=...)` appends `{rule_id, file_path, error}`; the audit worker stores the count and samples in `summary_metrics_json`.
4. **Why:** One enforcement point means new rules are safe by default; failures become visible and testable.
5. **Alternatives Considered:** Each rule calls the redactor itself; redact only at API/serialization time.
6. **Why Rejected:** Per-rule redaction is easy to forget; serialization-time redaction still leaves raw secrets in the DB and LLM prompts.
7. **Trade-offs:** Redaction is pattern-based, so unknown secret formats can still slip through; it costs a few regex passes per finding.
8. **Consequences:** Secrets never reach storage or the AI advisor via evidence; rule crashes show up in logs and audit summaries.
9. **When We Would Reconsider:** Adding a real secret-scanner (entropy + provider-verified patterns) behind the same boundary.
10. **Interview-Ready Explanation:** *"Redaction is enforced at one choke point, the registry, not left to each rule. And a failing rule is reported instead of looking like a clean scan: silent failures in a security tool are worse than noisy ones."*

---

### ADR-027: Logical-Line Scanning for Pattern Rules

1. **Decision:** Pattern rules scan *logical lines* (physical lines joined while brackets are unbalanced, capped at 12 lines) instead of single physical lines.
2. **Context / Problem:** Rules matched one physical line at a time, so formatter-style code such as `subprocess.run(\n cmd,\n shell=True\n)` was missed entirely.
3. **Chosen Approach:** `iter_logical_lines` yields `(start_line, end_line, text)`; findings carry the real line span and whitespace-compacted evidence.
4. **Why:** Cheap, language-agnostic, and removes the most common false-negative without needing a full parser per rule.
5. **Alternatives Considered:** Run regexes over the whole file with DOTALL; move every rule to tree-sitter queries.
6. **Why Rejected:** Whole-file DOTALL regex causes catastrophic matches across unrelated statements and wrong line numbers; tree-sitter rules are the right long-term direction but a much larger rewrite.
7. **Trade-offs:** Bracket counting ignores string literals, so odd strings can mis-join (bounded by the 12-line cap).
8. **Consequences:** Multi-line calls are detected with accurate start/end lines.
9. **When We Would Reconsider:** Migrating high-value rules (subprocess, SQL) to AST queries for true argument-level analysis.
10. **Interview-Ready Explanation:** *"Line-based regex misses multi-line calls, and whole-file regex gives bad line numbers. Joining physical lines into bounded logical lines fixed the common case cheaply, and AST queries are the planned upgrade."*

---

### ADR-028: Completed Snapshots and Repository-Scoped Resource Lookups

- **Status** — Implemented in M4.
- **Context and problem** — Analysis progress is persisted while ingestion runs. Selecting versions by processing time alone could expose partially indexed files or choose different versions across database engines. Several nested API lookups matched a record ID without checking its repository.
- **Chosen solution** — Default code-intelligence reads and audit dispatch select the latest completed snapshot. Ingestion status is read from analysis runs separately. Explicit chat session, audit, and symbol lookups verify the requested repository. Symbol neighbors are confined to the symbol's completed snapshot.
- **Why this approach was selected** — Existing relational keys can enforce the scope in the query, and the existing completion state can govern what readers see. Both changes fit the current schema and SQLite development workflow.
- **Alternatives considered** — Keep independent latest-version queries and filter their results in each caller, or introduce a separate published-version pointer on every repository.
- **Why alternatives were rejected** — Per-caller filtering would duplicate the selection rule. A published-version pointer would require a migration and transactional pointer updates. The first read-path correction only needed the existing completion state.
- **Implementation details** — `latest_completed_snapshot` in `packages/db/snapshots.py` filters by repository and status and explicitly sorts null processing timestamps last. `apps/api/app/api/v1/repositories.py` uses it for repository views, graph, search, reindex, and audit selection. The router joins audit and symbol records to their owning repository. `packages/code_intel/rag/service.py` verifies a supplied chat session before retrieval. `tests/test_repository_snapshots.py` covers mixed snapshot states and repository membership at the API boundary.
- **Trade-offs and limitations** — The repository detail can show a failed or running analysis alongside the previous successful snapshot. Older completed rows without a processing timestamp remain readable. Repository membership checks do not authenticate the caller or grant user-level permissions.
- **Scalability implications** — Selection is bounded to one version row, and relational predicates keep scoping in SQL. Repository listing still queries per repository. Measure that path before adding a composite index or batched selection query.
- **Consequences** — Reindex and audit dispatch require a completed snapshot. Explicit IDs outside the requested repository produce the same 404 as a missing record. Ingestion still needs its own publication and retry work.
- **When we should reconsider** — Revisit a published-version pointer if the product needs separate active snapshots by branch or atomic promotion of replacement indexes independently of analysis completion.
- **Interview explanation** — “RepoLens separates ingestion status from what users can query. Readers select completed snapshots, and nested lookups constrain the record through its repository relationship. This gives the UI stable evidence while work is running and makes scope part of the database query.”

---

### ADR-029: Publish Independent Repository Snapshots Atomically

- **Status** — Implemented in M4.
- **Context and problem** — The unique repository and commit pair forced re-ingestion to remove the existing snapshot before the replacement was ready. Progress commits also wrote partial indexes. A failed run could leave a shared placeholder that blocked retries.
- **Chosen solution** — Each submission gets its own version and run IDs. The worker claims the queued run, builds the index in memory, and commits its artifacts and completed state together. A failed attempt has its own terminal status and cannot replace the completed index.
- **Why this approach was selected** — The same commit can be re-indexed after a parser change or to restore missing source. Independent versions preserve existing findings, citations, and file IDs. Short progress transactions keep the database available during Git and embedding operations.
- **Alternatives considered** — Reuse the completed snapshot on the same commit or update it in place. Reuse would address duplicate submissions, while in-place replacement could retain the existing schema.
- **Why alternatives were rejected** — Reuse would prevent rebuilding existing indexes through ingestion. In-place replacement would invalidate existing evidence or require reconciling changes to prior symbols and file records.
- **Implementation details** — `services/worker/ingestion_worker.py` stages artifacts and handles rollback. `packages/db/snapshot_migration.py` upgrades the old unique constraint on SQLite and PostgreSQL. `apps/api/app/api/v1/repositories.py` assigns the draft IDs and seeds each SSE connection from persisted run state. `tests/test_audit_foundation.py` exercises failure and retry against a temporary Git repository.
- **Trade-offs and limitations** — Source, symbols, and vectors are staged in process memory, and repeated publication retains historical indexes. Jobs remain in process. A terminated application can leave an unfinished run, but a new submission starts independently.
- **Scalability implications** — Publication holds a database write transaction only during persistence. Large repositories need bounded staging, and repeated indexing needs a future retention policy.
- **Consequences** — An audit pinned to an older snapshot remains accessible. Re-ingestion of the same commit can publish a new index. Late clients can read the terminal progress result.
- **When we should reconsider** — Introduce durable dispatch or database-backed staging when restart recovery and repository size exceed the local worker model.
- **Interview explanation** — “A commit identifies Git content, and a snapshot identifies one analysis of that content. I separated those identities so retries never overwrite prior evidence and used one transaction as the publication boundary.”

---

### ADR-030: Resolve JavaScript and TypeScript Calls Through Local Imports

- **Status** — Implemented in M4.
- **Context and problem** — The extractor looked for an import-clause field that the installed Tree-sitter grammars do not expose. The resolver could then link a call to an unrelated same-named symbol in the repository.
- **Chosen solution** — Extract runtime ES import bindings from the grammar's named nodes. Resolve relative module specifiers through normalized repository paths and resolve named, default, and namespace bindings against the selected file.
- **Why this approach was selected** — The import declaration supplies evidence for both the intended module and the local identifier. It avoids depending on discovery order and does not require running code from the repository.
- **Alternatives considered** — Retain the repository-wide name fallback or integrate the TypeScript compiler's module resolver.
- **Why alternatives were rejected** — The fallback can create false graph edges. Compiler integration would add an external runtime and project configuration handling for cases that the current requirement does not need.
- **Implementation details** — `packages/code_intel/parsers/typescript_parser.py` extracts bindings and local export aliases. `packages/code_intel/graph/builder.py` joins paths against indexed files, maps explicit import names, and leaves unresolved JavaScript and TypeScript calls unlinked. `tests/test_dependency_extractor.py` covers ordinary imports, type-only imports, and external-name collisions.
- **Trade-offs and limitations** — TypeScript path aliases, package exports, barrel re-exports, and CommonJS destructured binding resolution remain outside this implementation. Dynamic receiver types are not inferred.
- **Scalability implications** — Relative module lookup checks a bounded list of file paths against an in-memory index. The parser does not need to build a compiler project for each repository.
- **Consequences** — A graph may have fewer edges when the only prior evidence was a global name match. Re-ingesting existing repositories applies the updated parser and resolver.
- **When we should reconsider** — When benchmark repositories show that aliases, re-exports, or dynamic dispatch account for a significant share of missed edges, compare a project-aware resolver against measured precision and cost.
- **Interview explanation** — “I used AST import bindings to constrain each cross-file lookup to the intended module. That made edges explainable and avoided linking unrelated same-named functions when a module could not be resolved.”

---

### ADR-031: Pin Source Navigation to the Producing Snapshot

- **Status** — Implemented in M4.
- **Context and problem** — The workspace passed a file name and discarded the line number. Looking up a historical finding against the latest file list can also show a different revision or another file with the same name.
- **Chosen solution** — Carry the snapshot ID, exact repository-relative path, and line range from the evidence to the source viewer. The API verifies repository membership and completion, and serves bounded windows from stored source.
- **Why this approach was selected** — Stored source preserves the coordinates used during analysis. An immutable snapshot makes navigation independent of concurrent ingestion.
- **Alternatives considered** — Link to the remote branch or show the retrieved code chunk. Both could display code without an additional source endpoint.
- **Why alternatives were rejected** — Branch contents can move, and chunks can have synthetic headers, overlap, or omit the context around a reference.
- **Implementation details** — `apps/api/app/api/v1/repositories.py` serves indexed source and returns the producing snapshot for search and chat. `apps/web/components/SourceExcerpt.tsx` requests an excerpt and highlights the evidence range. `packages/code_intel/rag/citation_validator.py` rejects guessed paths and invalid line coordinates and requires chat citations to be contained in retrieved evidence.
- **Trade-offs and limitations** — Older snapshots without stored source need re-ingestion. Valid citation coordinates establish that the text was retrieved. They do not establish that the generated prose follows from that text.
- **Scalability implications** — Source is fetched on demand and each response is capped by line count. Individual file size is already bounded during ingestion.
- **Consequences** — A graph node, search result, citation, or audit finding can open its own source revision even after a new snapshot is published.
- **When we should reconsider** — Revisit excerpt caching or precomputed line indexes if measured source browsing cost justifies them.
- **Interview explanation** — “Every evidence link carries a snapshot ID and exact line coordinates. That keeps it reproducible as the repository changes, and it lets the server reject locations that do not belong to the requested snapshot.”

---

### ADR-032: Report Audit Coverage and Evidence Provenance

- **Status** — Implemented in M4.
- **Context and problem** — Partial scans previously produced ordinary health scores. Graph enrichment replaced the detector's source and increased severity. Offline remediation could be labeled AI-assisted, and dashboard filters only searched findings already loaded.
- **Chosen solution** — Persist source coverage, syntax errors, and rule failures. Keep findings from partial scans and withhold health scores. Preserve detector provenance and store graph reachability as additional context. Require explicit opt-in for external remediation advice and filter findings in SQL before pagination.
- **Why this approach was selected** — Developers need to distinguish what the audit scanned, what a detector observed, and what a graph or model added. Applying filters in the database gives the same result regardless of which page is visible.
- **Alternatives considered** — Fail the entire audit after any missing file or rule error, or publish a score with an adjusted denominator.
- **Why alternatives were rejected** — A total failure discards reviewable evidence. Adjusting the denominator would not account for which rules or files were missed and would make comparisons misleading.
- **Implementation details** — `services/worker/audit_worker.py` records coverage and publishes findings. `packages/code_intel/security/graph_analyzer.py` attaches bounded call paths without relabeling the detector. `packages/code_intel/audit/ai_advisor.py` marks only returned Gemini advice. `apps/api/app/api/v1/repositories.py` scopes and filters findings before ordering and pagination. `apps/web/components/SecurityAuditDashboard.tsx` shows the audit outcome and fetches 25 results plus one to detect the next page.
- **Trade-offs and limitations** — Graph reachability depends on resolved calls and recognized entrypoints. A complete scan means the configured rules ran over the available indexed source. It is not a guarantee that every language or vulnerability class was understood.
- **Scalability implications** — Source is scanned in batches. SQL filters and stable ordering keep the dashboard response bounded, though deep offset pagination still requires the database to skip earlier matches.
- **Consequences** — Incomplete runs remain reviewable, older runs without recorded coverage are identified, and optional guidance has independent provenance.
- **When we should reconsider** — Revisit keyset pagination when measured high-offset queries warrant it. Change scoring only after coverage and rule-quality benchmarks support comparisons across repositories.
- **Interview explanation** — “The audit records coverage alongside each run and keeps detector, graph, and model evidence distinguishable. A partial scan still gives developers findings they can inspect, while the UI withholds a score that would imply broader coverage.”

---

## Milestone 5 Decisions

### ADR-033: Compare Git Trees and Bind Evidence to Indexed Snapshots

- **Status** — Implemented in M5.
- **Problem** — Indexed source excludes files and may have been built at another commit. A text-only comparison of the database cannot reliably establish file changes or renames.
- **Decision** — Fetch exactly the selected Git commit objects into a temporary bare repository. Use Git's raw tree diff for file status and rename similarity, then compare bounded UTF-8 blob line sequences. Map edit intervals to stored symbols only when the indexed text matches the blob and the language parser accepts the file. Cache the resulting report by repository, ordered snapshot pair, and algorithm version.
- **Alternatives** — Comparing only stored text would miss excluded files and Git rename information. Keeping a clone for each repository would allow offline comparisons at the cost of a cache lifecycle and more persistent storage.
- **Implementation** — `packages/code_intel/git.py` runs bounded Git commands. `packages/code_intel/impact/git_diff.py` reads raw entries and eligible blobs. `packages/code_intel/impact/analysis.py` verifies and maps source. `apps/api/app/api/v1/impact.py` enforces scope and persists the report. The existing ingestion endpoint can index by full SHA.
- **Trade-offs and scale** — An uncached comparison requires the remote to serve both commits. File status totals cover the tree diff within the Git output budget. The first 120 files, 16 MiB of blobs, and bounded per-file byte, line, and edit counts limit detailed analysis. Repeated comparisons reuse the saved result. PostgreSQL upgrade verification remains deferred.
- **Consequences** — Deleted findings can point at the base snapshot. Unsupported text, invalid syntax, and ambiguous declarations do not become invented symbol edits.
- **Reconsider when** — Repositories routinely exceed the detail budget or require offline comparison before a report exists.
- **Interview explanation** — “Git establishes what changed at the tree level. I only attach a symbol if the indexed source matches that Git blob, and each link keeps the snapshot where the evidence exists.”

### ADR-034: Traverse Recorded Consumers and Rank Review Priority

- **Status** — Implemented in M5.
- **Problem** — Stored edges point from callers to callees. A change is useful to review when its callers can be identified with finite paths, including on the old commit for deletions.
- **Decision** — Walk inbound edges with multi-source breadth-first search on each snapshot. Keep a visited symbol set and one shortest path per affected symbol. File-only edits may contribute direct cross-file dependency candidates with a lower score. Rank by depth and recognized entrypoint or export evidence using an explicitly heuristic score.
- **Alternatives** — Following outgoing edges would explain what the changed symbol calls. Enumerating all paths can multiply results on highly connected graphs and cycles.
- **Implementation** — `packages/code_intel/impact/analysis.py` queries only the current frontier, verifies both edge endpoints are in the same snapshot, and returns exact call-site locations. TypeScript exports are persisted with newly indexed symbol metadata.
- **Trade-offs and scale** — Four hops, bounded frontier batches, and bounded output keep work finite. A missing edge produces uncertainty, and one shortest path omits potentially useful alternatives. Previously indexed exports require re-ingestion to add declarations to their metadata.
- **Consequences** — The graph shows direct consumers before distant ones. A high score prioritizes review and cannot establish defect likelihood.
- **Reconsider when** — Measured graph coverage warrants typed resolution or reviewers need multiple competing paths per candidate.
- **Interview explanation** — “A reverse breadth-first walk finds the nearest recorded consumers. I traverse both snapshots separately, label file-level evidence explicitly, and expose the call sites behind each priority.”
- **Release verification** — The comparison flags report truncation when blob or line budgets omit file detail. Traversal checks for a recorded unvisited consumer beyond the last level, so a path ending exactly at the limit only triggers the depth warning when evidence was left out.
- **Historical graph correctness** — Python absolute imports resolve an exact file or package first, then a unique complete path under a source root. A similarly named file or ambiguous source-root match must not become a dependency edge. Re-index existing snapshots to rebuild edges with this resolver.

### ADR-035: Ground Impact Chat in Saved Report Evidence

- **Status** — Implemented in M5.
- **Context and problem** — General chat can retrieve indexed code relevant to a question. An impact question can also refer to an old or deleted definition, a particular comparison, and the exact graph path behind a priority score.
- **Chosen solution** — Give impact chat a report-scoped endpoint. Derive the evidence server-side from selected paths and Git edits, verify each excerpt against its completed snapshot, and validate the model's evidence IDs. Use a deterministic summary when the model is unavailable or the answer fails citation checks.
- **Why this approach was selected** — The saved report already captures change provenance and dependency paths on both sides. Its evidence can be reproduced in the source viewer without sending the entire report to the model.
- **Alternatives considered** — Use general chat's retrieval across code chunks or use only a deterministic summary. General retrieval may omit the exact historical path. A summary alone limits the ability to explain a question in context.
- **Implementation details** — `packages/code_intel/impact/explanation.py` ranks paths, loads their source, separates untrusted text from model instructions, and maps valid IDs to citation objects. `apps/api/app/api/v1/impact.py` scopes access to the repository and report. `apps/web/components/ImpactWorkspace.tsx` and `ChatAssistant.tsx` pass report context and open cited locations.
- **Trade-offs and limitations** — The answer represents a bounded evidence set. Valid citations provide verifiable coordinates, while sentence-level entailment still requires reviewer judgment. Impact conversations are transient in the browser.
- **Scalability implications** — The evidence set is limited to one selected path or up to three ranked paths plus a small number of matching Git ranges, with short excerpts loaded in one query.
- **Consequences** — Offline and provider-assisted answers share the same source-navigation contract and can link to old and new snapshots.
- **Reconsider when** — Reviews routinely need multiple explicit paths per question, durable discussion history, or stronger checks that each claim follows from its citations.
- **Interview explanation** — “The model explains evidence selected from an existing report. The server verifies each location before calling the provider and resolves the returned IDs back to the exact snapshot and source lines. If that check fails, the UI receives a summary built directly from the report.”
- **Release verification** — For a path-focused answer, fallback Git ranges must belong to one of the path roots in the same snapshot. A pure rename can have indexed definition and dependency citations without an edited line. The summary labels its file-level evidence explicitly.

---

## Milestone 6 Decisions

### ADR-036: Version PostgreSQL Storage and Record Embedding Provenance

- **Status** — Implemented in Batch 1. Verification results are tracked in the [M6 release record](M6_READINESS.md#batch-1-postgresql-storage).
- **Context** — PostgreSQL previously fell back to a text column if the optional adapter was missing. The same configured model name could describe hosted and deterministic vectors. Startup also attempted DDL without a PostgreSQL schema revision.
- **Decision** — Require the vector extension and use the SQLAlchemy pgvector adapter. Use a dimensionless native vector column with a check against each row's dimension. Keep SQLite JSON text. Record provider, model, and dimension on snapshots and chunks, and check the complete identity before semantic search. Select deterministic mode explicitly when no key is configured. An unsuccessful hosted embedding batch fails the operation.
- **Migration** — Use a small ordered revision for the fresh and known legacy shapes. Take a transaction-scoped advisory lock, convert valid legacy text or fixed-dimension vectors, verify dimensions, preserve primary and foreign keys, and record the revision only after the work succeeds. An extension administrator provisions `vector` separately. A migration role can run the bootstrap before the ordinary application role starts.
- **Alternatives considered** — A fixed-dimension column binds every snapshot to one dimension and would require a rewrite when the configured dimension changes. Keeping text postpones native validation. Alembic offers a broader revision and branching framework, while this batch has one PostgreSQL revision, an existing SQLite bootstrap, and no migration dependency. Revisit the runner when additional independent revisions or operational rollback requirements appear.
- **Trade-offs and limits** — PostgreSQL's vector representation uses float32. Converting a large text column can rewrite it and hold locks, so plan a maintenance window and backup. Legacy provider fields remain null until reindex because existing metadata cannot establish which service produced the values. Future vector indexes will need a dimension-specific strategy. This batch keeps Python-side ranking.
- **Implementation** — [PostgreSQL migration](../packages/db/postgres_migration.py) · [Models](../packages/db/models.py) · [Provider](../packages/code_intel/embeddings/provider.py) · [Retrieval](../packages/code_intel/retrieval/semantic_search.py) · [Validation](../tests/test_postgres_storage.py)
- **Interview explanation** — “A model name and a vector length do not establish a shared embedding space. We record the producer and validate it at retrieval. PostgreSQL enforces per-row dimensions, and a transactional revision moves legacy data in place without changing evidence IDs.”

---

### ADR-037: Bound Ingestion and Make Read Budgets Visible

- **Status** — Implemented in M6 Batch 2.
- **Problem** — The baseline staged every indexed artifact in one process, issued a symbol query per file, loaded every candidate vector and source chunk into Python, and rendered every graph node. In the 3,000-file fixture that meant 3,006 detail statements and a full-graph Chrome median of about 10 seconds.
- **Decision** — Keep the transaction that publishes a complete snapshot. Admit work within explicit source, parser-output, chunk, and embedding budgets. Batch detail reads. Filter and count semantic candidates in SQL, stream eligible vectors, and keep a top-k heap while computing exact cosine scores. Return a labeled graph preview under node, edge, and serialized item budgets. Retrieve a narrower file graph against the same snapshot when requested.
- **Alternatives and trade-offs** — Publishing partial snapshots would break the meaning of completed evidence. Scoring an arbitrary subset could silently miss the best search result, so over-budget semantic requests fail explicitly. Approximate vector indexing needs per-engine plans and quality measurements. File-scoped graph reads require another request, but preserve access beyond the overview. Complete detail still returns all files for existing clients.
- **Implementation** — The graph reads 32-row partitions and checks UTF-8 bytes for each admitted item. This keeps byte enforcement independent of cursor batching. [File admission](../packages/code_intel/file_filter.py) · [Ingestion stages](../services/worker/ingestion_worker.py) · [Semantic ranking](../packages/code_intel/retrieval/semantic_search.py) · [Detail and graph routes](../apps/api/app/api/v1/repositories.py) · [Graph UI](../apps/web/components/DependencyGraph.tsx) · [Benchmark record](M6_PERFORMANCE.md)
- **Scalability and consequences** — Repository detail has a fixed query count for a nonempty snapshot, while serialization grows with the number of files and symbols. Exact ranking grows with the accepted candidate count. Graph response and layout work are bounded by admitted items. Concurrent ingestion memory and checkout disk still need separate capacity controls.
- **When to revisit** — Revisit memory placement and repository paging when the supported fixture size or measured concurrency exceeds the single-worker envelope. Revisit ranking and graph budgets against query plans, recall, and rendering measurements.
- **Interview explanation** — “Limiting a response is only useful if it also bounds the work we want to control. I kept a complete-snapshot transaction, rejected oversize ingestion, and used streamed exact ranking for the accepted candidate set. Graph limits are visible, and opening a file stays on the same indexed snapshot.”

---

### ADR-038: Use Database Leases for Durable Jobs and Progress

- **Status** — Implemented in M6 Batch 3. Updates the dispatch and progress mechanisms described in ADR-004 and ADR-005 while keeping SSE and completed-snapshot reads.
- **Context** — Queued runs existed in the database, but FastAPI callbacks carried the requested commit or audit option. A restart could strand queued and running work. A process-local publisher could only notify SSE connections on the same API instance.
- **Decision** — Store job inputs alongside the run inside the enqueue transaction. A separate worker uses an atomic database claim, a deadline based on database time, and a fresh ownership token per attempt. PostgreSQL skips rows already locked by other claimants. SQLite serializes claim writes. Every progress write checks ownership. Publication checks ownership and holds the queue-row lock until it commits the complete evidence and terminal state and removes the active job.
- **Alternatives considered** — The existing callback model is convenient in one process but loses dispatch on restart. A Redis queue and pub/sub could improve wakeup latency at scale, but Redis delivery would need coordination with the database transaction, and subscribers would still need a persisted state for reconnects. The database already persists the evidence and job status, so polling and a database claim meet this batch's requirements without an outbox or another required service.
- **Trade-offs** — Delivery can occur more than once after expiry. Publishing a result is guarded for each run ID. Separate submissions create separate runs. Recovered workers rebuild from the beginning and can repeat Git and provider work. A branch is pinned after the first successful resolution. Checks use database time, and worker capacity is per process. One current state per run keeps storage independent of poll frequency and reconnects. Rapid intermediate stages can be missed.
- **Implementation** — [Queue and lease operations](../packages/db/jobs.py) · [Schema upgrade](../packages/db/job_migration.py) · [Worker process](../services/worker/runner.py) · [Ingestion](../services/worker/ingestion_worker.py) · [Audit](../services/worker/audit_worker.py) · [SSE and admission](../apps/api/app/api/v1/repositories.py)
- **Consequences and when to revisit** — A stopped worker can be replaced without exposing a partial index. Admission serializes briefly and each open stream polls one database row per second. Revisit wakeups and stream fan-out when polling load is measured as a bottleneck. Add separate retention, cancellation, or tenant quotas when deployment requirements call for them.
- **Interview explanation** — “A lease gives a worker temporary ownership. When a worker disappears, another worker can take over. We check the new attempt token in the same transaction that publishes results, so the previous owner cannot overwrite them if it wakes up later.”

---

### ADR-039: Project and Bound Lexical Retrieval

- **Status** — Implemented in M6 Batch 4.
- **Context** — At 5,000 files, exact search made 2,005 SQL calls and keyword search loaded full vector-bearing rows even though it scored text. PostgreSQL measured median wall times of about 1.2 seconds for both paths.
- **Decision** — Join and limit exact results in SQL. Give strict name and qualified-name matches precedence over substring matches. Preserve a separately bounded file fallback. For keywords, stream only the columns used to score, retain top-k in a heap, and then fetch winner evidence. Use stable tie-breaks within a snapshot.
- **Alternatives and trade-offs** — A B-tree can support equality but cannot remove a query per symbol or make a leading-wildcard match selective. Trigram indexes and native text ranking would require a separate assessment of storage cost and which matches and scores change. Native pgvector ordering was measured as a probe. Replacing production semantic ranking also requires reproducing its candidate admission, embedding compatibility, and scoring behavior.
- **Consequences** — Keyword scoring can still scan every candidate. Exact and keyword candidates tied under the previous unspecified order may appear in a different order, which can also affect RRF. The lexical projections and exact joins work on both engines. No approximate index or migration is required.
- **Implementation and reconsideration** — Revisit when scoped lexical scans or semantic transport dominate under representative production traffic. [Exact matching](../packages/code_intel/retrieval/exact_matcher.py) · [Keyword matching](../packages/code_intel/retrieval/keyword_search.py) · [PostgreSQL measurements](M6_READINESS.md#batch-4-postgresql-query-scalability)
- **Interview explanation** — “The SQL plan showed fast individual lookups, but the application made thousands of them. I moved the join to the database and measured the entire request. For keyword matching I changed what was transferred, while keeping the text score.”

---

### ADR-040: Render Answers from Validated Evidence Selections

- **Status** — Implemented in M6 Batch 5.
- **Context** — A valid citation establishes an indexed location, but arbitrary text attached to it can still invent claims. Provider errors and malformed replies also obscured how an answer was produced.
- **Decision** — Let Gemini select a short list of IDs from a closed, validated evidence set. Render repository locations and recorded impact facts on the server. Reject unknown IDs, extra response fields, and invalid output. Return a labeled local evidence summary when selection fails.
- **Alternatives and limits** — Retaining free-form prose with citation checks gives more fluent explanations but cannot establish claim support. A second model judging the first adds cost and an additional probabilistic checker. Extractive output is less expressive, and a model can still choose less relevant valid evidence.
- **Operational consequence** — No schema migration is needed for the additive chat provenance fields. The provider key travels in a header. Timeouts, retries and application fallback are bounded independently of citation validation.
- **Paths** — [Generation](../packages/code_intel/gemini.py) · [Prompt boundaries](../packages/code_intel/rag/prompt_builder.py) · [Ordinary chat](../packages/code_intel/rag/service.py) · [Change impact](../packages/code_intel/impact/explanation.py)
- **Interview explanation** — “A link proves where an excerpt came from. I let the model choose evidence and had the server render it, so a valid ID cannot turn an invented statement into a verified fact.”

---

### ADR-041: Deploy a Private Workspace with Explicit Schema Ownership

**Status** Accepted for the single-host deployment.

**Context and problem** Development started its database separately and the API and worker attempted schema initialization at startup. Exposing the existing unauthenticated application ports would also expose indexed source and job submission.

**Chosen solution** Run a PostgreSQL-backed Compose stack behind a loopback-bound Nginx listener with workspace authentication. Run a separate schema-owner migration before starting the API and worker under the runtime role. Browser API traffic shares the frontend origin and uses unbuffered SSE.

**Why and alternatives** Exposing the application ports would require separate browser origins and an application identity boundary. Adding per-user authorization would extend the product beyond one trusted workspace. Continuing startup migrations would require granting schema ownership or equivalent privileges to every API and worker instance. The existing PostgreSQL queue already coordinates claim, progress and recovery, so introducing Redis would add a new failure mode without taking over any required responsibility.

**Implementation** `infrastructure/docker/compose.production.yml` gates startup on PostgreSQL and the migration. `initialize-production.sql` establishes roles and default grants. `packages/db/migrate.py` invokes the existing migration and restricts revision writes. `packages/db/session.py` checks the runtime schema. `apps/api/app/main.py` separates process liveness from database readiness. `services/worker/runner.py` drains active leases on termination and exposes a local readiness probe.

**Trade-offs and consequences** Operators manage host access, TLS or tunneling, secrets, backups and Docker privileges. The shared edge credential gives workspace-wide access. API and worker can scale as separate processes against the durable queue, subject to host capacity, database connections and serialized admission. The single database remains a failure domain. Reconsider when deploying to multiple trust domains, when availability requires failover, or when recovery objectives require point-in-time recovery.

**Interview explanation** A startup dependency orders the rollout, a migration role owns DDL, and a runtime readiness query tells an operator whether an already running process can work. A health check can fail without losing durable jobs. A lease and atomic publication protect recovery after the process exits.

---

## Milestone 2 Technical Debt / Known Limitations

The following engineering limitations exist within the Milestone 2 static dependency graph engine and represent documented boundaries of purely static analysis:

1. **Static Dependency Resolution & Type Inference Limits:**
   - In dynamically typed languages (Python and untyped JavaScript), variable types cannot be inferred with 100% certainty without a full type-checking solver (e.g. Pyright or TypeScript LSP). When a variable `client` invokes `client.send()`, the target method is resolved if the import/instantiation is in scope; otherwise, it remains unlinked to prevent false-positive edges.
2. **Dynamic Dispatch & Runtime Polymorphism:**
   - When a base class method is overridden by multiple polymorphic subclasses (e.g. `renderer.render()`), static analysis links to the declared interface/base method rather than dynamically predicting which runtime subclass will execute.
3. **Reflection & Dynamic Metaprogramming:**
   - Invocations through runtime reflection (such as Python's `getattr(module, dynamic_string)()`, `eval()`, `exec()`, or dynamic `importlib.import_module()`) cannot be statically indexed to symbol nodes and are intentionally omitted from graph edge generation.
4. **Runtime Dependency Injection & Service Locators:**
   - Framework containers that bind interfaces to implementations dynamically at runtime (e.g. FastAPI `Depends()` providers passed as parameters, NestJS DI containers, or Spring-style service locators) are recognized at the endpoint decorator level, but runtime-injected concrete implementation swapping is not statically simulated.
5. **Unresolved External Package Calls:**
   - Calls to third-party dependencies outside the cloned repository (e.g. Python standard library `os.path.join`, third-party packages `httpx.get`, `react`, `lodash`) are recorded in import references but intentionally excluded from the internal symbol-to-symbol dependency graph to keep repository graph topologies developer-focused.
6. **Language & Framework Coverage Scope:**
   - Milestone 2 explicitly supports Python, TypeScript, TSX, and JavaScript. Supported framework annotations currently encompass FastAPI, Flask, SQLAlchemy, React Components/Hooks, and Next.js handlers. Grammars for Go, Rust, Java, and C++ are scheduled for subsequent roadmap expansions.

---

## Milestone 3 Technical Debt / Known Limitations

The following engineering limitations exist within the Milestone 3 Vector Embeddings & RAG Chat subsystem:

1. **Model Dimension Switching & Re-indexing Overhead:**
   - When re-indexing a repository with a different embedding dimension or provider model, existing `CodeChunk` vectors are updated in batch. On very large repositories (>100k chunks), re-indexing requires API rate quota planning.
2. **Zero-API-Key Offline Testing Provider:**
   - For offline unit tests and CI pipelines where `GEMINI_API_KEY` is not present, RepoLens falls back to `DeterministicLocalEmbeddingProvider`, which generates deterministic pseudo-semantic hash vectors. While functional for unit and integration testing, production deployments must configure a valid `GEMINI_API_KEY` to enable full deep semantic representations via `models/gemini-embedding-2`.
3. **Static Citation Validation Line Drift:**
   - Citations are validated against the repository version commit hash indexed in the database. If a user inspects a live branch that has drifted from the indexed commit hash without re-triggering ingestion, line offsets may slightly diverge until re-indexing occurs.
4. **Token Truncation on Very Broad Queries:**
   - In extremely large repositories where hundreds of chunks match a generic query, the top-k cutoff (`limit=10`) bounds the context window. Multi-turn iterative refinement and hierarchical repository map summarization are scheduled for Milestone 4.

---
## Milestone 4 Technical Debt / Known Limitations (running list)

1. **Pre-existing indexes need a re-ingest:** versions ingested before ADR-023 have no stored source; audits fail with a clear message.
2. **No schema migrations yet:** tables are created via `create_all`; only SQLite dev DBs get ad-hoc `ALTER TABLE`. Alembic is planned before deployment.
3. **Most rules are pattern matches (`STATIC_RULE`):** they are labelled honestly now, but there is still no data-flow/taint analysis, so they cannot prove user input reaches a sink.
4. **Entrypoint detection is Python-only:** TypeScript/Express routes are not yet marked as `api_endpoint`.

---
*End of Architecture Decision Records — RepoLens Platform*
