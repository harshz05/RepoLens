"""Measure RepoLens read paths against a disposable PostgreSQL 16/pgvector database."""

import argparse
import asyncio
import contextvars
import json
import math
import os
import statistics
import time
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from apps.api.app.main import app
from packages.code_intel.embeddings.provider import DeterministicLocalEmbeddingProvider
from packages.code_intel.retrieval.keyword_search import KeywordSearcher
from packages.code_intel.retrieval.hybrid_engine import HybridRetrievalEngine
from packages.db.session import get_async_session, initialize_database


capture = contextvars.ContextVar("capture", default=None)


async def seed(connection, files):
    statements = (
        """INSERT INTO repositories (id, github_url, owner, name, default_branch, is_private, created_at)
           SELECT prefix, 'https://github.com/fixture/' || prefix, 'fixture', prefix, 'main', false, now()
           FROM unnest(ARRAY['focus','other']) prefix""",
        """INSERT INTO repository_versions
           (id, repository_id, commit_hash, branch, processed_at, status, embedding_provider, embedding_model, embedding_dimension)
           SELECT prefix || '-v', prefix, repeat('a',40), 'main', now(), 'COMPLETED',
                  :provider, :model, 768 FROM unnest(ARRAY['focus','other']) prefix""",
        """INSERT INTO files (id, repository_version_id, path, language, line_count, byte_size, sha256_hash)
           SELECT prefix || '-f-' || n, prefix || '-v', 'src/unit_' || n || '.py', 'python', 12, 450, repeat('a',64)
           FROM unnest(ARRAY['focus','other']) prefix CROSS JOIN generate_series(1,:files) n""",
        """INSERT INTO symbols (id, file_id, name, fully_qualified_name, kind, start_line, end_line, start_col, end_col, created_at)
           SELECT prefix || '-s-' || n, prefix || '-f-' || n,
                  CASE WHEN n % 5 = 0 THEN 'handle' ELSE 'work_' || n END,
                  'unit_' || n || CASE WHEN n % 5 = 0 THEN '.handle' ELSE '.work_' || n END,
                  'function', 2, 8, 0, 0, now()
           FROM unnest(ARRAY['focus','other']) prefix CROSS JOIN generate_series(1,:files) n""",
        """INSERT INTO dependencies (id, caller_symbol_id, callee_symbol_id, dependency_type, file_id, line_number)
           SELECT prefix || '-d-' || n, prefix || '-s-' || n, prefix || '-s-' || (n-1),
                  'call', prefix || '-f-' || n, 6
           FROM unnest(ARRAY['focus','other']) prefix CROSS JOIN generate_series(2,:files) n""",
        """INSERT INTO code_chunks (id, file_id, symbol_id, symbol_fqn, language, start_line, end_line,
                                     content, token_count, embedding_provider, embedding_model, embedding_dimension, embedding, created_at)
           SELECT replace(s.id,'-s-','-c-'), s.file_id, s.id, s.fully_qualified_name, 'python', 2, 8,
                  'def ' || s.name || '(): # ' || repeat('process item ',12), 30,
                  :provider, :model, 768, array_fill((1 + length(s.name))::real, ARRAY[768])::vector, now()
           FROM symbols s""",
    )
    provider = DeterministicLocalEmbeddingProvider(dimension=768)
    for statement in statements:
        await connection.execute(text(statement), dict(files=files, provider=provider.provider_id, model=provider.model_name))


async def measure(engine, operation, repeats, readers):
    calls = []
    token = capture.set(calls)
    try:
        initial = await operation()
    finally:
        capture.reset(token)
    async def sample():
        started = time.perf_counter()
        await operation()
        return (time.perf_counter() - started) * 1000

    times = [await sample() for _ in range(repeats)]
    concurrent = []
    for _ in range(math.ceil(repeats / readers)):
        concurrent.extend(await asyncio.gather(*(sample() for _ in range(readers))))
    plans = []
    seen = set()
    async with engine.connect() as connection:
        for statement, parameters in calls:
            if statement in seen:
                continue
            seen.add(statement)
            plan = (await connection.exec_driver_sql(
                "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement, parameters,
            )).scalar_one()
            plans.append({"sql": statement, "plan": json.loads(plan) if isinstance(plan, str) else plan})
            if len(plans) == 12:
                break
    def p95(values):
        return round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 2)

    return {"queries": len(calls), "p50_ms": round(statistics.median(times), 2), "p95_ms": p95(times),
            "concurrent_p95_ms": p95(concurrent), "output": initial, "plans": plans}


async def benchmark(url, sizes, repeats, readers):
    engine = create_async_engine(url, pool_size=5, max_overflow=0)
    sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def remember(_, __, statement, parameters, ___, executemany):
        calls = capture.get()
        if calls is not None and not executemany and statement.lstrip().upper().startswith(("SELECT", "WITH")):
            calls.append((statement, parameters))

    async def request_session():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_async_session] = request_session
    output = {}
    try:
        async with engine.begin() as connection:
            version = int(await connection.scalar(text("SHOW server_version_num")))
            if version // 10000 != 16 or await connection.scalar(text("SELECT to_regclass('repositories')")):
                raise RuntimeError("Use a fresh disposable PostgreSQL 16 database")
            await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            output["environment"] = {
                "postgres": version, "pgvector": await connection.scalar(text(
                    "SELECT extversion FROM pg_extension WHERE extname='vector'")),
                "work_mem": await connection.scalar(text("SHOW work_mem")),
                "cpu": os.cpu_count(), "readers": readers, "repeats": repeats,
            }
        await initialize_database(engine)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://benchmark") as client:
            async def api(path):
                response = await client.get("/api/v1/repositories" + path)
                response.raise_for_status()
                return len(response.content)

            async def retrieve(mode, query):
                async with sessions() as db:
                    if mode == "keyword":
                        chunks = await KeywordSearcher.search(db, "focus-v", query)
                        return [[item.chunk_id, item.score] for item in chunks]
                    result = await HybridRetrievalEngine.retrieve(
                        db, "focus-v", query, mode=mode, provider=DeterministicLocalEmbeddingProvider(dimension=768),
                        expand_graph_context=True,
                    )
                    return [[item.chunk_id, item.score] for item in result.chunks]

            async def native_vector():
                async with sessions() as db:
                    rows = await db.execute(text("""
                        SELECT c.id FROM code_chunks c JOIN files f ON c.file_id=f.id
                        WHERE f.repository_version_id='focus-v' AND c.embedding IS NOT NULL
                        ORDER BY c.embedding <=> array_fill(1::real, ARRAY[768])::vector, c.id
                        LIMIT 10
                    """))
                    return list(rows.scalars())

            for size in sizes:
                async with engine.begin() as connection:
                    await connection.execute(text("TRUNCATE repositories CASCADE"))
                    await seed(connection, size)
                    for table in ("repositories", "repository_versions", "files", "symbols", "dependencies", "code_chunks"):
                        await connection.execute(text(f"ANALYZE {table}"))
                    size_bytes = await connection.scalar(text("""
                        SELECT sum(pg_total_relation_size(oid)) FROM pg_class
                        WHERE relnamespace=current_schema()::regnamespace AND relkind='r'
                    """))
                metrics = {"relation_bytes": int(size_bytes)}
                operations = {
                    "list": lambda: api(""), "detail": lambda: api("/focus"), "graph": lambda: api("/focus/graph"),
                    "symbol": lambda: api("/focus/symbols/focus-s-5/dependencies"),
                    "impact_snapshots": lambda: api("/focus/impact/snapshots"),
                    "exact": lambda: retrieve("exact", "handle"), "semantic": lambda: retrieve("semantic", "handle"),
                    "keyword": lambda: retrieve("keyword", "process item"), "hybrid": lambda: retrieve("hybrid", "handle"),
                    "native_vector_probe": native_vector,
                }
                for name, operation in operations.items():
                    metrics[name] = await measure(engine, operation, repeats, readers)
                output[str(size)] = metrics
        return output
    finally:
        app.dependency_overrides.pop(get_async_session, None)
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", nargs="+", type=int, default=[500, 5000])
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--readers", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    url = make_url(os.environ["REPOLENS_PG_TEST_URL"])
    if url.drivername != "postgresql+asyncpg" or url.database != "repolens_test":
        parser.error("REPOLENS_PG_TEST_URL must target a fresh disposable PostgreSQL database named repolens_test")
    if min(args.sizes) < 6 or max(args.sizes) > 10000 or args.repeats < 20 or not 1 <= args.readers <= 5:
        parser.error("Require 6–10,000 files, at least 20 repeats, and 1–5 readers")
    result = asyncio.run(benchmark(url, args.sizes, args.repeats, args.readers))
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    for size, metrics in result.items():
        print(size, json.dumps({key: {k: v for k, v in metric.items() if k not in ("plans", "output")}
                               if isinstance(metric, dict) else metric for key, metric in metrics.items()}))


if __name__ == "__main__":
    main()
