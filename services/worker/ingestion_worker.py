import json
import math
import os
import re
import shutil
import tempfile
import hashlib
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, update
from packages.db.jobs import JobClaim

from packages.db.models import (
    AnalysisRun, AuditRun, BackgroundJob, CodeChunk, Dependency, File, FileContent, Repository,
    RepositoryVersion, Symbol, generate_uuid_str,
)
from packages.code_intel.chunking.chunker import ASTAwareChunker
from packages.code_intel.embeddings.provider import BaseEmbeddingProvider, get_embedding_provider, validate_vectors
from packages.code_intel.file_filter import RepositoryBudgetExceeded, scan_repository_files
from packages.code_intel.parsers.registry import parser_registry
from packages.code_intel.graph.builder import DependencyGraphBuilder
from packages.code_intel.git import fetch_commits, run_git
from packages.code_intel.models import ExtractedFileContext

MAX_INDEXED_FILES = 5_000
MAX_SOURCE_BYTES = 32 * 1024 * 1024
MAX_AST_RECORDS = 60_000  # symbols, references and import records held while resolving the graph
MAX_INDEX_CHUNKS = 12_000
MAX_EMBEDDING_VALUES = 8_000_000

def validate_github_url(url: str) -> bool:
    """Validate that URL points safely to a public Git remote."""
    try:
        parsed = urlsplit(url.strip())
    except ValueError:
        return False
    host = parsed.netloc.lower()
    parts = parsed.path.strip("/").removesuffix(".git").split("/")
    return (
        parsed.scheme == "https"
        and host in {"github.com", "gitlab.com"}
        and not parsed.query
        and not parsed.fragment
        and (len(parts) == 2 if host == "github.com" else len(parts) >= 2)
        and all(re.fullmatch(r"[A-Za-z0-9_.-]+", part) and part not in {".", ".."} for part in parts)
    )

async def emit_progress(
    session: AsyncSession,
    analysis_run: AnalysisRun | AuditRun,
    step: str,
    progress: float,
    details: str,
    *,
    job: JobClaim | None = None,
    fenced: bool = False,
):
    """Commit progress and atomically release terminal jobs."""
    if job is not None:
        if not fenced:
            await job.fence(session)
        if step in {"COMPLETED", "FAILED"}:
            await job.finish(session)
    if step == "COMPLETED":
        analysis_run.error_log = None
    analysis_run.current_step = step
    analysis_run.progress_percentage = progress
    analysis_run.step_details = details[:2000]
    await session.commit()

def run_progress(run: AnalysisRun | AuditRun, id_key: str) -> dict:
    return {
        id_key: run.id,
        "step": run.current_step,
        "progress": run.progress_percentage,
        "details": run.step_details,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def parse_repo_owner_name(github_url: str) -> tuple[str, str]:
    """Extract the namespace and project name from a validated remote."""
    owner, name = urlsplit(github_url).path.strip("/").removesuffix(".git").rsplit("/", 1)
    return owner, name

async def run_ingestion_pipeline(
    analysis_run_id: str, session: AsyncSession, *, commit_sha: str | None = None, job: JobClaim | None = None,
) -> None:
    """Build draft records in memory and publish them together on completion."""
    if job is None:
        claim = await session.execute(
            update(AnalysisRun)
            .where(
                AnalysisRun.id == analysis_run_id, AnalysisRun.status == "QUEUED",
                ~select(BackgroundJob.id).where(BackgroundJob.analysis_run_id == analysis_run_id).exists(),
            )
            .values(status="IN_PROGRESS", started_at=datetime.now(timezone.utc))
            .returning(AnalysisRun.id)
        )
        if claim.scalar_one_or_none() is None:
            await session.rollback()
            return

    run = await session.get(AnalysisRun, analysis_run_id)
    version_id = run.repository_version_id
    version = await session.get(RepositoryVersion, version_id)
    temp_dir: Path | None = None

    async def progress(step, percent, details, *, fenced=False):
        if job is None:
            await emit_progress(session, run, step, percent, details)
        else:
            await emit_progress(session, run, step, percent, details, job=job, fenced=fenced)

    try:
        repo = await session.get(Repository, version.repository_id)
        if os.getenv("REPOLENS_ENV") == "production" and not validate_github_url(repo.github_url):
            raise ValueError("The repository remote is not an allowed public HTTPS Git URL")
        version.status = "IN_PROGRESS"
        await progress("CLONING", 10.0, f"Cloning repository {repo.github_url}...")
        temp_dir = Path(tempfile.mkdtemp(prefix=f"repolens_{analysis_run_id}_"))
        if commit_sha:
            await run_git("init", "--quiet", cwd=temp_dir, timeout=10)
            await fetch_commits(temp_dir, repo.github_url, commit_sha)
            await run_git("checkout", "--quiet", "--detach", commit_sha, cwd=temp_dir, timeout=30)
        else:
            await run_git(
                "clone", "--depth", "1", "--single-branch", "--branch", version.branch,
                "--", repo.github_url, str(temp_dir), timeout=120,
            )
        commit_hash = (await run_git("rev-parse", "--verify", "HEAD^{commit}", cwd=temp_dir, timeout=10)).decode().strip()
        if commit_sha and commit_hash != commit_sha:
            raise RuntimeError("Git checked out a different commit than requested")
        if len(commit_hash) != 40 or any(char not in "0123456789abcdef" for char in commit_hash):
            raise RuntimeError("Git did not return a valid commit hash")

        pin_branch = job is not None and commit_sha is None
        if pin_branch:
            await job.fence(session)
            await job.pin_commit(session, commit_hash)
        await progress("FILTERING", 25.0, "Scanning files & applying security filters...", fenced=pin_branch)
        scanned = scan_repository_files(temp_dir, max_files=MAX_INDEXED_FILES, max_source_bytes=MAX_SOURCE_BYTES)
        if not scanned:
            raise RuntimeError("No indexable source files found")

        await progress("PARSING", 40.0, f"Discovered {len(scanned)} source files.")
        files: list[File] = []
        contents: list[FileContent] = []
        symbols: list[Symbol] = []
        contexts: list[ExtractedFileContext] = []
        file_ids: dict[str, str] = {}
        symbol_ids: dict[str, str] = {}
        ast_records = 0
        progress_interval = max(10, math.ceil(len(scanned) / 100))

        for index, (rel_path, language, line_count, byte_size) in enumerate(scanned, start=1):
            path = rel_path.as_posix()
            source = (temp_dir / rel_path).read_bytes()
            file_id = generate_uuid_str()
            file_ids[path] = file_id
            files.append(File(
                id=file_id, repository_version_id=version_id, path=path, language=language,
                line_count=line_count, byte_size=byte_size, sha256_hash=hashlib.sha256(source).hexdigest(),
            ))
            contents.append(FileContent(file_id=file_id, content=source.decode("utf-8", errors="ignore")))
            context = parser_registry.parse_file(source, path)
            if context is not None:
                ast_records += len(context.symbols) + len(context.calls) + len(context.imports)
                if ast_records > MAX_AST_RECORDS:
                    raise RepositoryBudgetExceeded(f"Repository exceeds {MAX_AST_RECORDS} extracted AST records")
                contexts.append(context)
                for symbol in context.symbols:
                    symbol_id = generate_uuid_str()
                    symbol_ids[symbol.fully_qualified_name] = symbol_id
                    symbols.append(Symbol(
                        id=symbol_id, file_id=file_id, name=symbol.name,
                        fully_qualified_name=symbol.fully_qualified_name, kind=symbol.kind,
                        start_line=symbol.start_line, end_line=symbol.end_line,
                        start_col=symbol.start_col, end_col=symbol.end_col,
                        signature=symbol.signature, docstring=symbol.docstring,
                        metadata_json=json.dumps(symbol.metadata, default=str) if symbol.metadata else None,
                    ))
            if index % progress_interval == 0 or index == len(scanned):
                await progress(
                    "PARSING", round(40 + index / len(scanned) * 25, 1),
                    f"Parsed {index}/{len(scanned)} files ({len(symbols)} symbols extracted).",
                )

        await progress("GRAPH_BUILDING", 70.0, "Resolving dependency relationships...")
        resolved = DependencyGraphBuilder(contexts).resolve_dependencies(
            symbol_db_map=symbol_ids, file_db_map=file_ids,
        )
        dependencies = [
            Dependency(
                caller_symbol_id=edge.caller_symbol_id, callee_symbol_id=edge.callee_symbol_id,
                dependency_type=edge.dependency_type, file_id=edge.file_id, line_number=edge.line_number,
            )
            for edge in resolved if edge.caller_symbol_id and edge.callee_symbol_id and edge.file_id
        ]

        await progress("EMBEDDING", 78.0, "Preparing code chunks...")
        context_by_path = {context.file_path: context for context in contexts}
        provider = get_embedding_provider()
        chunks = []
        for file, content in zip(files, contents, strict=True):
            chunks.extend(ASTAwareChunker.chunk_file(
                code_str=content.content, file_path=file.path, language=file.language,
                context=context_by_path.get(file.path), symbol_db_map=symbol_ids,
            ))
            if len(chunks) > MAX_INDEX_CHUNKS:
                raise RepositoryBudgetExceeded(f"Repository exceeds {MAX_INDEX_CHUNKS} code chunks")
            if len(chunks) * provider.dimension > MAX_EMBEDDING_VALUES:
                raise RepositoryBudgetExceeded(f"Repository exceeds {MAX_EMBEDDING_VALUES} embedding values")
        await progress("EMBEDDING", 82.0, f"Embedding {len(chunks)} code chunks...")
        vectors = await asyncio.to_thread(
            provider.embed_documents, [(chunk.metadata_title, chunk.content) for chunk in chunks],
        )
        validate_vectors(vectors, len(chunks), provider.dimension)

        await progress("FINALIZING", 95.0, "Publishing repository snapshot...")
        if job is not None:
            await job.fence(session)
        session.add_all(files)
        await session.flush()
        session.add_all(contents)
        session.add_all(symbols)
        await session.flush()
        session.add_all(dependencies)
        session.add_all([
            CodeChunk(
                file_id=file_ids[chunk.file_path], symbol_id=chunk.symbol_id, symbol_fqn=chunk.symbol_fqn,
                language=chunk.language, start_line=chunk.start_line, end_line=chunk.end_line,
                content=chunk.content, token_count=chunk.token_count,
                embedding_model=provider.model_name, embedding_dimension=provider.dimension,
                embedding_provider=provider.provider_id, embedding=vector,
            )
            for chunk, vector in zip(chunks, vectors, strict=True)
        ])
        now = datetime.now(timezone.utc)
        version.commit_hash = commit_hash
        version.status = "COMPLETED"
        version.processed_at = now
        version.embedding_model = provider.model_name
        version.embedding_dimension = provider.dimension
        version.embedding_provider = provider.provider_id
        run.status = "COMPLETED"
        run.completed_at = now
        await progress(
            "COMPLETED", 100.0,
            f"Indexed {len(files)} files, {len(symbols)} symbols, {len(dependencies)} edges, and {len(chunks)} chunks.",
            fenced=True,
        )

    except (Exception, asyncio.CancelledError) as exc:
        await session.rollback()
        if job is not None:
            raise
        run = await session.get(AnalysisRun, analysis_run_id)
        version = await session.get(RepositoryVersion, version_id)
        version.status = "FAILED"
        run.status = "FAILED"
        run.completed_at = datetime.now(timezone.utc)
        if isinstance(exc, TimeoutError):
            run.error_log = "Git operation timed out"
        elif isinstance(exc, asyncio.CancelledError):
            run.error_log = "Ingestion canceled"
        else:
            run.error_log = str(exc)
        await emit_progress(session, run, "FAILED", 0.0, f"Error: {run.error_log[:500]}")
        if isinstance(exc, asyncio.CancelledError):
            raise
    finally:
        if temp_dir is not None:
            shutil.rmtree(temp_dir, ignore_errors=True)


async def reindex_repository_version(
    version_id: str, session: AsyncSession, provider: BaseEmbeddingProvider | None = None,
) -> int:
    """
    Re-index all CodeChunks for an existing repository version with active embedding provider.
    Used when embedding model or dimensionality changes.
    """
    provider = provider or get_embedding_provider()

    ver_stmt = select(RepositoryVersion).where(
        RepositoryVersion.id == version_id, RepositoryVersion.status == "COMPLETED",
    ).with_for_update()
    ver_res = await session.execute(ver_stmt)
    version = ver_res.scalar_one_or_none()
    if not version:
        return 0

    limit = min(MAX_INDEX_CHUNKS, MAX_EMBEDDING_VALUES // provider.dimension)
    files = select(File.id).where(File.repository_version_id == version_id)
    chunk_stmt = select(CodeChunk.id, CodeChunk.symbol_fqn, CodeChunk.content).where(
        CodeChunk.file_id.in_(files)
    ).limit(limit + 1)
    chunks = (await session.execute(chunk_stmt)).all()
    if not chunks:
        return 0
    if len(chunks) > limit:
        raise RepositoryBudgetExceeded(f"Reindex exceeds the {limit:,}-chunk embedding budget")

    # Build doc items
    doc_items = [(f"Chunk {c.id} | {c.symbol_fqn or 'code'}", c.content) for c in chunks]
    embeddings = await asyncio.to_thread(provider.embed_documents, doc_items)
    validate_vectors(embeddings, len(chunks), provider.dimension)
    await session.execute(update(CodeChunk), [
        dict(id=chunk.id, embedding=embedding, embedding_model=provider.model_name,
             embedding_dimension=provider.dimension, embedding_provider=provider.provider_id)
        for chunk, embedding in zip(chunks, embeddings, strict=True)
    ])

    version.embedding_model = provider.model_name
    version.embedding_dimension = provider.dimension
    version.embedding_provider = provider.provider_id
    await session.commit()
    return len(chunks)
