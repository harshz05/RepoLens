"""Benchmark real ingestion and HTTP handlers using an isolated SQLite database."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
import sqlite3
import statistics
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import psutil


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=RepoLens benchmark", "-c", "user.email=benchmark@example.invalid", *args],
        cwd=path, text=True,
    ).strip()


def synthetic_repository(path, count):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    for index in range(count):
        prefix = f"from unit_{(index - 1):05} import work_{(index - 1):05}\n\n" if index else ""
        value = f"work_{(index - 1):05}() + {index}" if index else "1"
        (path / f"unit_{index:05}.py").write_text(
            f"{prefix}def work_{index:05}():\n    return {value}\n", encoding="utf-8",
        )
    git(path, "add", ".")
    git(path, "commit", "-qm", "base")
    base = git(path, "rev-parse", "HEAD")
    # Spread edits across the chain so comparisons exercise both detail and traversal.
    for index in range(0, count, max(1, count // 140)):
        file = path / f"unit_{index:05}.py"
        file.write_text(file.read_text(encoding="utf-8").rstrip() + " + 5\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-qm", "target")
    return path, base, git(path, "rev-parse", "HEAD")


class Measurements:
    def __init__(self):
        self.statements = 0

    def count_statement(self, *_):
        self.statements += 1

    async def run(self, operation, repeats):
        times, cpu_times, queries, payloads = [], [], [], []
        process = psutil.Process()
        peak = process.memory_info().rss
        initial = peak
        stop = threading.Event()
        last_sample = time.perf_counter()
        longest_gap = 0.0

        def sample():
            nonlocal peak, last_sample, longest_gap
            while not stop.wait(0.01):
                now = time.perf_counter()
                longest_gap = max(longest_gap, now - last_sample)
                last_sample = now
                peak = max(peak, process.memory_info().rss)

        sampler = threading.Thread(target=sample, daemon=True)
        sampler.start()
        try:
            for _ in range(repeats):
                before = self.statements
                cpu_before = process.cpu_times()
                start = time.perf_counter()
                result = await operation()
                times.append((time.perf_counter() - start) * 1000)
                cpu_after = process.cpu_times()
                cpu_times.append((cpu_after.user + cpu_after.system - cpu_before.user - cpu_before.system) * 1000)
                queries.append(self.statements - before)
                if hasattr(result, "content"):
                    result.raise_for_status()
                    payloads.append(len(result.content))
        finally:
            stop.set()
            sampler.join()
        return result, {
            "samples": repeats, "ms": [round(value, 2) for value in times],
            "process_cpu_ms": [round(value, 2) for value in cpu_times],
            "longest_sampler_gap_ms": round(longest_gap * 1000, 2),
            "p50_ms": round(statistics.median(times), 2),
            "p95_ms": round(sorted(times)[math.ceil(0.95 * repeats) - 1], 2) if repeats >= 20 else None,
            "sql": queries, "payload_bytes": payloads,
            "rss_initial_mib": round(initial / 2**20, 2), "rss_sampled_peak_mib": round(peak / 2**20, 2),
        }


async def compare_graph_iteration(request, measurements, repeats):
    """Alternate graph cursor variants on the same loaded snapshot."""
    from unittest.mock import patch

    from apps.api.app.api.v1 import repositories

    async def per_row(result):
        async for row in result:
            yield row

    variants = [("per_row", per_row), ("partitioned", repositories._graph_rows)]
    samples = {name: [] for name, _ in variants}
    expected_response = None
    for index in range(repeats):
        ordered = reversed(variants) if index % 2 else variants
        for name, iterator in ordered:
            with patch.object(repositories, "_graph_rows", iterator):
                response, measurement = await measurements.run(request, 1)
            if expected_response is None:
                expected_response = response.content
            elif response.content != expected_response:
                raise AssertionError("Graph iterator changed the response bytes")
            samples[name].append(measurement)
    return samples


async def benchmark(args, work):
    # Set these before importing application modules. The target is always new and disposable.
    database_file = work / "benchmark.db"
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{database_file.as_posix()}"
    os.environ["GEMINI_API_KEY"] = ""
    os.environ["EMBEDDING_DIMENSION"] = "768"
    from unittest.mock import patch

    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import delete, event

    from apps.api.app.main import app
    from packages.db.models import AnalysisRun, ImpactReport, Repository, RepositoryVersion
    from packages.db.session import AsyncSessionLocal, engine, init_db
    from services.worker import ingestion_worker

    if args.repo:
        if not args.base or not args.target:
            raise ValueError("--repo requires --base and --target SHAs")
        path, base, target = args.repo.resolve(), args.base, args.target
    else:
        path, base, target = synthetic_repository(work / "git", args.files)
    await init_db()
    measurements = Measurements()
    event.listen(engine.sync_engine, "before_cursor_execute", measurements.count_statement)
    try:
        async with AsyncSessionLocal() as session:
            session.add(Repository(id="bench", owner="fixtures", name="benchmark", github_url=path.as_uri()))
            await session.commit()
        ingestion = []
        for label, sha in (("base", base), ("target", target)):
            async with AsyncSessionLocal() as session:
                session.add(RepositoryVersion(id=label, repository_id="bench", commit_hash=f"pending-{label}",
                                              branch="main", status="PENDING"))
                await session.flush()
                run = AnalysisRun(repository_version_id=label)
                session.add(run)
                await session.commit()
                stages = []
                started = time.perf_counter()

                original_emit = ingestion_worker.emit_progress

                async def record_stage(session, run, step, percent, details, **kwargs):
                    await original_emit(session, run, step, percent, details, **kwargs)
                    if not stages or stages[-1]["step"] != step:
                        stages.append({"step": step, "elapsed_ms": round((time.perf_counter() - started) * 1000, 2)})

                with patch.object(ingestion_worker, "emit_progress", record_stage):
                    _, timing = await measurements.run(
                        lambda: ingestion_worker.run_ingestion_pipeline(run.id, session, commit_sha=sha), 1,
                    )
                if run.status != "COMPLETED":
                    raise RuntimeError(run.error_log)
                ingestion.append({**timing, "stage_events": stages})

        prefix = "/api/v1/repositories/bench"
        payload = {"base_version_id": "base", "target_version_id": "target"}
        output = {"ingestion": ingestion}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://bench") as client:
            async def search():
                return await client.post(f"{prefix}/search", json={"query": "work return function", "mode": "semantic"})

            detail, output["detail"] = await measurements.run(lambda: client.get(prefix), args.repeat)
            if args.only != "ingestion":
                async def get_graph():
                    return await client.get(f"{prefix}/graph")

                graph, output["graph"] = await measurements.run(get_graph, args.repeat)
                if args.compare_graph_iteration:
                    output["graph_iteration_ab"] = await compare_graph_iteration(get_graph, measurements, args.repeat)
            if args.only == "all":
                _, output["semantic"] = await measurements.run(search, args.repeat)

            # The only patched boundary accepts this known local Git fixture.
            # Comparison, parsing, graph traversal, cache and serialization remain real.
            if args.only == "all":
                async def cold_compare():
                    return await client.post(f"{prefix}/impact", json=payload)

                cold = []
                with patch("apps.api.app.api.v1.impact.validate_github_url", return_value=True):
                    for _ in range(3):
                        async with AsyncSessionLocal() as session:
                            await session.execute(delete(ImpactReport))
                            await session.commit()
                        impact, timing = await measurements.run(cold_compare, 1)
                        cold.append(timing)
                    _, output["impact_cached"] = await measurements.run(cold_compare, args.repeat)
                output["impact_cold"] = cold

        repository = detail.json()
        # Cross-run database IDs are random. Compare the actual symbol/file evidence independently.
        comparable_files = sorted(
            ({**{key: value for key, value in file.items() if key not in {"id", "symbols"}},
              "symbols": sorted(
                  ({key: value for key, value in symbol.items() if key != "id"} for symbol in file["symbols"]),
                  key=lambda symbol: (symbol["start_line"], symbol["end_line"], symbol["fully_qualified_name"]),
              )} for file in repository["files"]), key=lambda file: file["path"],
        )
        output.update({
            "environment": {"platform": platform.platform(), "python": platform.python_version(),
                            "sqlite": sqlite3.sqlite_version, "psutil": psutil.__version__,
                            "cpu_threads": os.cpu_count(), "ram_mib": round(psutil.virtual_memory().total / 2**20)},
            "fixture": args.repo.name if args.repo else f"synthetic-{args.files}", "base": base, "target": target,
            "counts": {name: repository[name] for name in ("total_files", "total_symbols", "total_dependencies", "total_chunks")},
            "indexed_source_bytes": sum(item["byte_size"] for item in repository["files"]),
            "database_bytes": database_file.stat().st_size,
            "detail_evidence_sha256": hashlib.sha256(json.dumps(comparable_files, sort_keys=True).encode()).hexdigest(),
        })
        if args.only != "ingestion":
            graph_data = graph.json()
            output.update(graph_nodes=len(graph_data["nodes"]), graph_edges=len(graph_data["edges"]),
                          graph_truncated=graph_data.get("truncated", False))
            if args.artifacts:
                args.artifacts.mkdir(parents=True, exist_ok=True)
                (args.artifacts / f'{output["fixture"]}.json').write_text(
                    json.dumps({"repo": repository, "graph": graph_data}), encoding="utf-8",
                )
        if args.only == "all":
            impact_data = impact.json()
            output.update(impact_files=impact_data["total_files"], impact_detail_files=len(impact_data["files"]),
                          impact_results=len(impact_data["impacts"]), impact_truncated=impact_data["truncated"])
        return output
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=100)
    parser.add_argument("--repeat", type=int, default=20)
    parser.add_argument("--only", choices=("all", "graph", "ingestion"), default="all",
                        help="isolate graph or ingestion profiling; detail is always verified")
    parser.add_argument("--compare-graph-iteration", action="store_true",
                        help="compare graph cursor strategies on the same application and snapshot")
    parser.add_argument("--artifacts", type=Path)
    parser.add_argument("--repo", type=Path, help="existing local clone with both pinned commits")
    parser.add_argument("--base")
    parser.add_argument("--target")
    args = parser.parse_args()
    if args.files < 2 or args.repeat < 1:
        parser.error("--files must be at least 2 and --repeat must be positive")
    if args.compare_graph_iteration and args.only == "ingestion":
        parser.error("--compare-graph-iteration requires the graph workload")
    with tempfile.TemporaryDirectory(prefix="repolens-benchmark-") as directory:
        print(json.dumps(asyncio.run(benchmark(args, Path(directory)))))


if __name__ == "__main__":
    main()
