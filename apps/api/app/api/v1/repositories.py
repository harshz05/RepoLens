import asyncio
import json
from collections import defaultdict
from io import StringIO
from uuid import uuid4
from typing import List, Dict, Optional
from urllib.parse import urlsplit
from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncResult, AsyncSession
from sqlalchemy.orm import raiseload
from sqlalchemy import select, func, desc, or_, case
from sqlalchemy.exc import IntegrityError

from packages.db.session import get_async_session, AsyncSessionLocal
from packages.db.snapshots import latest_completed_snapshot
from packages.db.models import (
    Repository,
    RepositoryVersion,
    AnalysisRun,
    File,
    FileContent,
    Symbol,
    Dependency,
    CodeChunk,
    ChatSession,
    ChatMessage,
    Citation,
    AuditRun,
    SecurityFinding,
    QualityFinding,
)
from services.worker.ingestion_worker import (
    run_progress,
    validate_github_url,
    parse_repo_owner_name,
    run_ingestion_pipeline,
    reindex_repository_version,
    EventBroker,
)
from services.worker.audit_worker import run_audit_pipeline
from packages.code_intel.retrieval.hybrid_engine import HybridRetrievalEngine
from packages.code_intel.retrieval.semantic_search import SemanticBudgetExceeded
from packages.code_intel.rag.service import CodebaseRAGService
from packages.code_intel.embeddings.provider import EmbeddingProviderError, get_embedding_provider
from apps.api.app.schemas import (
    IngestRepositoryRequest,
    IngestRepositoryResponse,
    RepositorySummarySchema,
    AnalysisRunSchema,
    SymbolSchema,
    GraphNodeSchema,
    GraphEdgeSchema,
    RepositoryGraphResponse,
    SymbolDependencyDetailResponse,
    SearchRequest,
    SearchResponse,
    SearchResultItemSchema,
    IndexedSourceSchema,
    GraphContextSchema,
    ChatRequest,
    ChatResponse,
    CitationSchema,
    ChatMessageSchema,
    ChatSessionSchema,
    ReindexResponse,
    AuditTriggerRequest,
    AuditRunResponse,
    SecurityFindingSchema,
    QualityFindingSchema,
    AuditSummarySchema,
)

GRAPH_NODE_LIMIT = 1_000
GRAPH_EDGE_LIMIT = 2_500
GRAPH_ITEM_BYTES = 1024 * 1024

router = APIRouter(prefix="/repositories", tags=["Repositories"])


async def _latest_analysis_run(db: AsyncSession, repository_id: str) -> AnalysisRun | None:
    statement = (
        select(AnalysisRun)
        .join(RepositoryVersion)
        .where(RepositoryVersion.repository_id == repository_id)
        .order_by(AnalysisRun.started_at.desc().nulls_first(), AnalysisRun.id)
        .limit(1)
    )
    return await db.scalar(statement)


async def _repository_audit(db: AsyncSession, repository_id: str, audit_id: str) -> AuditRun:
    statement = (
        select(AuditRun)
        .join(RepositoryVersion)
        .where(AuditRun.id == audit_id, RepositoryVersion.repository_id == repository_id)
        .options(raiseload("*"))
    )
    audit = await db.scalar(statement)
    if audit is None:
        raise HTTPException(status_code=404, detail="Audit run not found")
    return audit


async def _latest_snapshot_audit(db: AsyncSession, version_id: str) -> AuditRun | None:
    return await db.scalar(
        select(AuditRun)
        .where(AuditRun.repository_version_id == version_id)
        .order_by(AuditRun.started_at.desc().nulls_first(), AuditRun.id)
        .options(raiseload("*"))
        .limit(1)
    )


@router.post("/ingest", response_model=IngestRepositoryResponse, status_code=status.HTTP_201_CREATED)
async def ingest_repository(
    payload: IngestRepositoryRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_async_session)
):
    """
    Ingest a public GitHub repository asynchronously.
    Validates URL, initializes DB records, and launches ingestion worker background task.
    """
    url = payload.github_url.strip()
    if not validate_github_url(url):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid repository URL. Must be a valid public GitHub or GitLab URL (e.g. https://github.com/owner/repo)"
        )

    owner, name = parse_repo_owner_name(url)

    # Check or create Repository
    stmt = select(Repository).where(Repository.owner == owner, Repository.name == name)
    result = await db.execute(stmt)
    repo = result.scalar_one_or_none()

    if not repo:
        repo = Repository(
            github_url=url,
            owner=owner,
            name=name,
            default_branch=payload.branch,
        )
        try:
            async with db.begin_nested():
                db.add(repo)
                await db.flush()
        except IntegrityError:
            repo = await db.scalar(stmt)
            if repo is None:
                raise
    if urlsplit(repo.github_url).netloc.lower() != urlsplit(url).netloc.lower():
        raise HTTPException(status_code=409, detail="Repository namespace is already indexed from a different host")

    # Create RepositoryVersion
    repo_version = RepositoryVersion(
        repository_id=repo.id,
        commit_hash=f"pending-{uuid4().hex}",
        branch=payload.branch if payload.commit_sha is None else "(detached)",
        status="PENDING",
    )
    db.add(repo_version)
    await db.flush()

    # Create AnalysisRun
    analysis_run = AnalysisRun(
        repository_version_id=repo_version.id,
        status="QUEUED",
        current_step="QUEUED",
        progress_percentage=0.0,
        step_details="Analysis run queued...",
    )
    db.add(analysis_run)
    await db.commit()

    # Helper function for background task with standalone session
    async def worker_task(run_id: str):
        async with AsyncSessionLocal() as bg_session:
            if payload.commit_sha is None:
                await run_ingestion_pipeline(run_id, bg_session)
            else:
                await run_ingestion_pipeline(run_id, bg_session, commit_sha=payload.commit_sha.lower())

    background_tasks.add_task(worker_task, analysis_run.id)

    return IngestRepositoryResponse(
        repository_id=repo.id,
        repository_version_id=repo_version.id,
        analysis_run_id=analysis_run.id,
        owner=owner,
        name=name,
        status="QUEUED",
        message="Repository ingestion started successfully."
    )

@router.get("", response_model=List[RepositorySummarySchema])
async def list_repositories(db: AsyncSession = Depends(get_async_session)):
    """List all ingested repositories and their latest statistics."""
    stmt = select(Repository).order_by(desc(Repository.created_at))
    res = await db.execute(stmt)
    repos = res.scalars().all()

    summaries = []
    for repo in repos:
        latest_ver = await latest_completed_snapshot(db, repo.id)

        latest_status = "PENDING"
        if latest_ver is None:
            run = await _latest_analysis_run(db, repo.id)
            if run is not None:
                latest_status = run.status
        total_files = 0
        total_loc = 0
        total_symbols = 0
        total_dependencies = 0
        total_chunks = 0
        emb_model = None
        emb_dim = None
        lang_breakdown: Dict[str, int] = {}

        if latest_ver:
            latest_status = latest_ver.status
            emb_model = latest_ver.embedding_model
            emb_dim = latest_ver.embedding_dimension

            # Files & LOC
            file_stmt = select(File).where(File.repository_version_id == latest_ver.id)
            file_res = await db.execute(file_stmt)
            files = file_res.scalars().all()

            total_files = len(files)
            total_loc = sum(f.line_count for f in files)

            for f in files:
                lang_breakdown[f.language] = lang_breakdown.get(f.language, 0) + 1

            # Symbol count, Dependency count, Chunk count
            if files:
                file_ids = [f.id for f in files]
                sym_stmt = select(func.count(Symbol.id)).where(Symbol.file_id.in_(file_ids))
                sym_res = await db.execute(sym_stmt)
                total_symbols = sym_res.scalar() or 0

                dep_stmt = select(func.count(Dependency.id)).where(Dependency.file_id.in_(file_ids))
                dep_res = await db.execute(dep_stmt)
                total_dependencies = dep_res.scalar() or 0

                chunk_stmt = select(func.count(CodeChunk.id)).where(CodeChunk.file_id.in_(file_ids))
                chunk_res = await db.execute(chunk_stmt)
                total_chunks = chunk_res.scalar() or 0

        summaries.append(
            RepositorySummarySchema(
                id=repo.id,
                github_url=repo.github_url,
                owner=repo.owner,
                name=repo.name,
                default_branch=repo.default_branch,
                created_at=repo.created_at,
                latest_status=latest_status,
                total_files=total_files,
                total_loc=total_loc,
                total_symbols=total_symbols,
                total_dependencies=total_dependencies,
                total_chunks=total_chunks,
                embedding_model=emb_model,
                embedding_dimension=emb_dim,
                language_breakdown=lang_breakdown,
            )
        )

    return summaries

@router.get("/{id}")
async def get_repository_detail(id: str, db: AsyncSession = Depends(get_async_session)):
    """Get detailed file tree, symbols, dependencies count, and latest analysis status for a repository."""
    stmt = select(Repository).where(Repository.id == id)
    res = await db.execute(stmt)
    repo = res.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    latest_ver = await latest_completed_snapshot(db, repo.id)

    files_list = []
    language_breakdown: dict[str, int] = {}
    total_symbols = 0
    total_dependencies = 0
    total_chunks = 0
    analysis_run_data = None

    analysis_run = await _latest_analysis_run(db, repo.id)
    if analysis_run:
        analysis_run_data = AnalysisRunSchema(
            id=analysis_run.id,
            status=analysis_run.status,
            current_step=analysis_run.current_step,
            progress_percentage=analysis_run.progress_percentage,
            step_details=analysis_run.step_details,
            error_log=analysis_run.error_log,
            started_at=analysis_run.started_at,
            completed_at=analysis_run.completed_at,
        )

    if latest_ver:
        # Files, Symbols, Dependencies, Chunks
        file_stmt = select(File).where(File.repository_version_id == latest_ver.id)
        file_res = await db.execute(file_stmt)
        files = file_res.scalars().all()

        symbols_by_file = defaultdict(list)
        if files:
            scope = select(File.id).where(File.repository_version_id == latest_ver.id)
            dep_count_stmt = select(func.count(Dependency.id)).where(Dependency.file_id.in_(scope))
            dep_res = await db.execute(dep_count_stmt)
            total_dependencies = dep_res.scalar() or 0

            chunk_count_stmt = select(func.count(CodeChunk.id)).where(CodeChunk.file_id.in_(scope))
            chunk_res = await db.execute(chunk_count_stmt)
            total_chunks = chunk_res.scalar() or 0
            symbol_rows = await db.scalars(
                select(Symbol).where(Symbol.file_id.in_(scope))
                .order_by(Symbol.file_id, Symbol.start_line, Symbol.id)
            )
            for symbol in symbol_rows:
                symbols_by_file[symbol.file_id].append(symbol)

        for f in files:
            language_breakdown[f.language] = language_breakdown.get(f.language, 0) + 1
            symbols = symbols_by_file.get(f.id, [])
            total_symbols += len(symbols)

            files_list.append({
                "id": f.id,
                "path": f.path,
                "language": f.language,
                "line_count": f.line_count,
                "byte_size": f.byte_size,
                "symbol_count": len(symbols),
                "symbols": [
                    {
                        "id": s.id,
                        "name": s.name,
                        "fully_qualified_name": s.fully_qualified_name,
                        "kind": s.kind,
                        "start_line": s.start_line,
                        "end_line": s.end_line,
                        "signature": s.signature,
                        "docstring": s.docstring,
                    }
                    for s in symbols
                ]
            })

    return {
        "id": repo.id,
        "github_url": repo.github_url,
        "owner": repo.owner,
        "name": repo.name,
        "default_branch": repo.default_branch,
        "created_at": repo.created_at,
        "version_id": latest_ver.id if latest_ver else None,
        "total_files": len(files_list),
        "total_loc": sum(f["line_count"] for f in files_list),
        "total_symbols": total_symbols,
        "total_dependencies": total_dependencies,
        "total_chunks": total_chunks,
        "embedding_model": latest_ver.embedding_model if latest_ver else None,
        "embedding_dimension": latest_ver.embedding_dimension if latest_ver else None,
        "latest_analysis_run": analysis_run_data,
        "language_breakdown": language_breakdown,
        "files": files_list,
    }

@router.get("/{id}/versions/{version_id}/source", response_model=IndexedSourceSchema)
async def get_indexed_source(
    id: str,
    version_id: str,
    file_path: str = Query(..., min_length=1),
    start_line: int = Query(1, ge=1),
    limit: int = Query(100, ge=1, le=200),
    db: AsyncSession = Depends(get_async_session),
):
    statement = (
        select(RepositoryVersion.commit_hash, FileContent.content)
        .select_from(File)
        .join(RepositoryVersion)
        .outerjoin(FileContent)
        .where(
            RepositoryVersion.id == version_id,
            RepositoryVersion.repository_id == id,
            RepositoryVersion.status == "COMPLETED",
            File.path == file_path,
        )
    )
    result = (await db.execute(statement)).one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="File not found in this repository snapshot")
    commit_hash, content = result
    if content is None:
        raise HTTPException(status_code=404, detail="Indexed source is unavailable for this snapshot. Re-ingest to store it.")

    # Match the universal-newline behavior used when counting physical file lines.
    lines = [line.removesuffix("\n") for line in StringIO(content, newline=None)]
    if start_line > max(1, len(lines)):
        raise HTTPException(status_code=416, detail="Requested line is outside the indexed source")
    return IndexedSourceSchema(
        version_id=version_id, commit_hash=commit_hash, file_path=file_path,
        start_line=start_line, total_lines=len(lines), lines=lines[start_line - 1 : start_line - 1 + limit],
    )

async def _graph_rows(result: AsyncResult):
    """Fetch a partition per driver transition while enforcing the byte budget row by row."""
    async for partition in result.partitions():
        for row in partition:
            yield row


@router.get("/{id}/graph", response_model=RepositoryGraphResponse)
async def get_repository_graph(
    id: str,
    file_path: Optional[str] = Query(None, description="Filter graph nodes/edges to specific file"),
    kind: Optional[str] = Query(None, description="Filter symbols by kind (e.g. function, class, api_endpoint)"),
    version_id: str | None = Query(None, max_length=36),
    symbols: list[str] | None = Query(None, max_length=12, description="Restrict the graph to these symbol IDs"),
    db: AsyncSession = Depends(get_async_session),
):
    """
    Get full or scoped dependency graph for a repository.
    Returns nodes (symbols) and directed edges (dependencies) formatted for React Flow.
    """
    stmt = select(Repository).where(Repository.id == id)
    res = await db.execute(stmt)
    repo = res.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    if version_id:
        latest_ver = await db.scalar(select(RepositoryVersion).where(
            RepositoryVersion.id == version_id, RepositoryVersion.repository_id == id,
            RepositoryVersion.status == "COMPLETED",
        ))
        if latest_ver is None:
            raise HTTPException(status_code=404, detail="Completed graph snapshot not found in this repository")
    else:
        latest_ver = await latest_completed_snapshot(db, repo.id)

    if not latest_ver:
        return RepositoryGraphResponse(
            repository_id=repo.id,
            version_id="",
            total_nodes=0,
            total_edges=0,
            nodes=[],
            edges=[],
            files_count=0,
            languages={},
        )

    scope = select(File.id).where(File.repository_version_id == latest_ver.id)
    if symbols:
        scope = scope.where(File.id.in_(select(Symbol.file_id).where(Symbol.id.in_(symbols))))
    if file_path:
        scope = scope.where(File.path == file_path)
    languages = dict((await db.execute(
        select(File.language, func.count()).where(File.id.in_(scope)).group_by(File.language)
    )).all())

    symbols_stmt = select(Symbol, File.path).join(File, Symbol.file_id == File.id).where(File.id.in_(scope))
    if symbols:
        symbols_stmt = symbols_stmt.where(Symbol.id.in_(symbols))
    if kind:
        symbols_stmt = symbols_stmt.where(Symbol.kind == kind)
    reasons = []
    remaining_bytes = GRAPH_ITEM_BYTES
    nodes: List[GraphNodeSchema] = []
    symbol_rows = await db.stream(
        symbols_stmt.order_by(File.path, Symbol.start_line, Symbol.id)
        .limit(GRAPH_NODE_LIMIT + 1).execution_options(yield_per=32)
    )
    try:
        async for symbol, path in _graph_rows(symbol_rows):
            if len(nodes) == GRAPH_NODE_LIMIT:
                reasons.append("node_limit")
                break
            node = GraphNodeSchema(
                id=symbol.id, label=symbol.name, fqn=symbol.fully_qualified_name, kind=symbol.kind,
                file_path=path, line_range=(symbol.start_line, symbol.end_line),
                signature=symbol.signature, docstring=symbol.docstring,
            )
            item_bytes = len(node.model_dump_json().encode("utf-8")) + 1
            if item_bytes > remaining_bytes:
                reasons.append("byte_limit")
                break
            remaining_bytes -= item_bytes
            nodes.append(node)
    finally:
        await symbol_rows.close()

    edges: List[GraphEdgeSchema] = []
    if nodes:
        ids = [node.id for node in nodes]
        edge_rows = await db.stream(
            select(Dependency, File.path).join(File, Dependency.file_id == File.id).where(
                Dependency.caller_symbol_id.in_(ids), Dependency.callee_symbol_id.in_(ids),
                File.id.in_(scope),
            ).order_by(File.path, Dependency.line_number, Dependency.id)
            .limit(GRAPH_EDGE_LIMIT + 1).execution_options(yield_per=32)
        )
        try:
            async for dependency, path in _graph_rows(edge_rows):
                if len(edges) == GRAPH_EDGE_LIMIT:
                    reasons.append("edge_limit")
                    break
                edge = GraphEdgeSchema(
                    id=f"edge-{dependency.id}", source=dependency.caller_symbol_id,
                    target=dependency.callee_symbol_id, type=dependency.dependency_type,
                    label=dependency.dependency_type, line_number=dependency.line_number, file_path=path,
                )
                item_bytes = len(edge.model_dump_json().encode("utf-8")) + 1
                if item_bytes > remaining_bytes:
                    if "byte_limit" not in reasons:
                        reasons.append("byte_limit")
                    break
                remaining_bytes -= item_bytes
                edges.append(edge)
        finally:
            await edge_rows.close()

    return RepositoryGraphResponse(
        repository_id=repo.id, version_id=latest_ver.id,
        total_nodes=len(nodes), total_edges=len(edges), nodes=nodes, edges=edges,
        files_count=sum(languages.values()), languages=languages,
        truncated=bool(reasons), truncation_reasons=reasons,
    )


@router.get("/{id}/symbols/{symbol_id}/dependencies", response_model=SymbolDependencyDetailResponse)
async def get_symbol_dependencies(
    id: str,
    symbol_id: str,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Get upstream callers and downstream callees for a specific symbol.
    """
    sym_stmt = (
        select(Symbol, File)
        .join(File, Symbol.file_id == File.id)
        .join(RepositoryVersion)
        .where(
            Symbol.id == symbol_id,
            RepositoryVersion.repository_id == id,
            RepositoryVersion.status == "COMPLETED",
        )
    )
    result = (await db.execute(sym_stmt)).one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="Symbol not found")

    symbol, file_obj = result
    file_path = file_obj.path
    snapshot_symbol_ids = (
        select(Symbol.id)
        .join(File)
        .where(File.repository_version_id == file_obj.repository_version_id)
    )

    # Outgoing dependencies (symbol is caller)
    out_stmt = select(Dependency).where(
        Dependency.caller_symbol_id == symbol_id,
        Dependency.callee_symbol_id.in_(snapshot_symbol_ids),
    )
    out_res = await db.execute(out_stmt)
    out_deps = out_res.scalars().all()

    callee_ids = [d.callee_symbol_id for d in out_deps]
    callees = []
    if callee_ids:
        callee_stmt = select(Symbol).where(Symbol.id.in_(callee_ids))
        callee_res = await db.execute(callee_stmt)
        callees = callee_res.scalars().all()

    # Incoming dependencies (symbol is callee)
    in_stmt = select(Dependency).where(
        Dependency.callee_symbol_id == symbol_id,
        Dependency.caller_symbol_id.in_(snapshot_symbol_ids),
    )
    in_res = await db.execute(in_stmt)
    in_deps = in_res.scalars().all()

    caller_ids = [d.caller_symbol_id for d in in_deps]
    callers = []
    if caller_ids:
        caller_stmt = select(Symbol).where(Symbol.id.in_(caller_ids))
        caller_res = await db.execute(caller_stmt)
        callers = caller_res.scalars().all()

    incoming_edges = [
        GraphEdgeSchema(
            id=f"edge-{d.id}",
            source=d.caller_symbol_id,
            target=d.callee_symbol_id,
            type=d.dependency_type,
            label=d.dependency_type,
            line_number=d.line_number,
        )
        for d in in_deps
    ]

    outgoing_edges = [
        GraphEdgeSchema(
            id=f"edge-{d.id}",
            source=d.caller_symbol_id,
            target=d.callee_symbol_id,
            type=d.dependency_type,
            label=d.dependency_type,
            line_number=d.line_number,
        )
        for d in out_deps
    ]

    return SymbolDependencyDetailResponse(
        symbol=SymbolSchema(
            id=symbol.id,
            name=symbol.name,
            fully_qualified_name=symbol.fully_qualified_name,
            kind=symbol.kind,
            start_line=symbol.start_line,
            end_line=symbol.end_line,
            signature=symbol.signature,
            docstring=symbol.docstring,
            file_path=file_path,
        ),
        file_path=file_path,
        callers=[
            SymbolSchema(
                id=s.id,
                name=s.name,
                fully_qualified_name=s.fully_qualified_name,
                kind=s.kind,
                start_line=s.start_line,
                end_line=s.end_line,
                signature=s.signature,
                docstring=s.docstring,
            )
            for s in callers
        ],
        callees=[
            SymbolSchema(
                id=s.id,
                name=s.name,
                fully_qualified_name=s.fully_qualified_name,
                kind=s.kind,
                start_line=s.start_line,
                end_line=s.end_line,
                signature=s.signature,
                docstring=s.docstring,
            )
            for s in callees
        ],
        incoming_edges=incoming_edges,
        outgoing_edges=outgoing_edges,
    )

# --- Milestone 3 Endpoints: Search, Chat, Sessions, Reindex ---

@router.post("/{id}/search", response_model=SearchResponse)
async def search_repository(
    id: str,
    payload: SearchRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Execute multi-signal hybrid, semantic vector, or exact symbol search across indexed code chunks.
    """
    stmt = select(Repository).where(Repository.id == id)
    res = await db.execute(stmt)
    repo = res.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    latest_ver = await latest_completed_snapshot(db, repo.id)
    if not latest_ver:
        return SearchResponse(query=payload.query, total_results=0, results=[])

    try:
        retrieval_res = await HybridRetrievalEngine.retrieve(
            session=db,
            repository_version_id=latest_ver.id,
            query=payload.query,
            mode=payload.mode,
            limit=payload.limit,
            file_filter=payload.file_path,
            language_filter=payload.language,
            kind_filter=payload.kind,
            expand_graph_context=True,
        )
    except EmbeddingProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except SemanticBudgetExceeded as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    result_items = []
    for c in retrieval_res.chunks:
        g_ctx = None
        if c.graph_context:
            g_ctx = GraphContextSchema(
                symbol_fqn=c.graph_context.symbol_fqn,
                kind=c.graph_context.kind,
                callers=c.graph_context.callers,
                callees=c.graph_context.callees,
            )
        result_items.append(
            SearchResultItemSchema(
                chunk_id=c.chunk_id,
                file_path=c.file_path,
                symbol_fqn=c.symbol_fqn,
                kind=c.symbol_kind,
                start_line=c.start_line,
                end_line=c.end_line,
                content=c.content,
                score=c.score,
                match_type=c.match_type,
                graph_context=g_ctx,
                embedding_model=c.embedding_model,
            )
        )

    return SearchResponse(
        query=payload.query,
        version_id=latest_ver.id,
        total_results=len(result_items),
        results=result_items,
    )

@router.post("/{id}/chat", response_model=ChatResponse)
async def chat_with_repository(
    id: str,
    payload: ChatRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Execute grounded conversational inquiry with verified code citations and graph evidence.
    """
    try:
        chat_data = await CodebaseRAGService.chat(
            session=db,
            repository_id=id,
            message=payload.message,
            chat_session_id=payload.session_id,
        )
    except ValueError as val_err:
        raise HTTPException(status_code=404, detail=str(val_err))
    except EmbeddingProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except SemanticBudgetExceeded as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    return ChatResponse(
        session_id=chat_data["session_id"],
        version_id=chat_data["version_id"],
        message_id=chat_data["message_id"],
        response=chat_data["response"],
        citations=[
            CitationSchema(
                file_path=c["file_path"],
                start_line=c["start_line"],
                end_line=c["end_line"],
                symbol_name=c.get("symbol_name"),
                snippet=c["snippet"],
                confidence_score=c["confidence_score"],
            )
            for c in chat_data["citations"]
        ],
        retrieved_chunks=[
            SearchResultItemSchema(
                chunk_id=rc["chunk_id"],
                file_path=rc["file_path"],
                symbol_fqn=rc.get("symbol_fqn"),
                kind=rc.get("kind"),
                start_line=rc["start_line"],
                end_line=rc["end_line"],
                content=rc["content"],
                score=rc["score"],
                match_type=rc["match_type"],
                graph_context=GraphContextSchema(
                    symbol_fqn=rc["graph_context"]["symbol_fqn"],
                    kind=rc["graph_context"]["kind"],
                    callers=rc["graph_context"]["callers"],
                    callees=rc["graph_context"]["callees"],
                ) if rc.get("graph_context") else None,
            )
            for rc in chat_data["retrieved_chunks"]
        ],
    )

@router.get("/{id}/chat/sessions", response_model=List[ChatSessionSchema])
async def list_chat_sessions(
    id: str,
    db: AsyncSession = Depends(get_async_session),
):
    """
    List all chat sessions and message history for a repository.
    """
    stmt = (
        select(ChatSession)
        .where(ChatSession.repository_id == id)
        .order_by(desc(ChatSession.updated_at))
    )
    res = await db.execute(stmt)
    sessions = res.scalars().all()

    result = []
    for s in sessions:
        msg_stmt = (
            select(ChatMessage)
            .where(ChatMessage.chat_session_id == s.id)
            .order_by(ChatMessage.created_at)
        )
        msg_res = await db.execute(msg_stmt)
        messages = msg_res.scalars().all()

        msg_list = []
        for m in messages:
            cit_stmt = select(Citation).where(Citation.message_id == m.id)
            cit_res = await db.execute(cit_stmt)
            cits = cit_res.scalars().all()

            msg_list.append(
                ChatMessageSchema(
                    id=m.id,
                    role=m.role,
                    content=m.content,
                    created_at=m.created_at,
                    citations=[
                        CitationSchema(
                            file_path=c.file_path,
                            start_line=c.start_line,
                            end_line=c.end_line,
                            symbol_name=None,
                            snippet=c.text_snippet,
                            confidence_score=c.confidence_score,
                        )
                        for c in cits
                    ],
                )
            )

        result.append(
            ChatSessionSchema(
                id=s.id,
                repository_id=s.repository_id,
                title=s.title,
                created_at=s.created_at,
                updated_at=s.updated_at,
                messages=msg_list,
            )
        )

    return result

@router.get("/{id}/chat/sessions/{session_id}", response_model=ChatSessionSchema)
async def get_chat_session_detail(
    id: str,
    session_id: str,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Get detailed chat session history with citations.
    """
    stmt = select(ChatSession).where(ChatSession.id == session_id, ChatSession.repository_id == id)
    res = await db.execute(stmt)
    sess = res.scalar_one_or_none()
    if not sess:
        raise HTTPException(status_code=404, detail="Chat session not found")

    msg_stmt = (
        select(ChatMessage)
        .where(ChatMessage.chat_session_id == sess.id)
        .order_by(ChatMessage.created_at)
    )
    msg_res = await db.execute(msg_stmt)
    messages = msg_res.scalars().all()

    msg_list = []
    for m in messages:
        cit_stmt = select(Citation).where(Citation.message_id == m.id)
        cit_res = await db.execute(cit_stmt)
        cits = cit_res.scalars().all()

        msg_list.append(
            ChatMessageSchema(
                id=m.id,
                role=m.role,
                content=m.content,
                created_at=m.created_at,
                citations=[
                    CitationSchema(
                        file_path=c.file_path,
                        start_line=c.start_line,
                        end_line=c.end_line,
                        symbol_name=None,
                        snippet=c.text_snippet,
                        confidence_score=c.confidence_score,
                    )
                    for c in cits
                ],
            )
        )

    return ChatSessionSchema(
        id=sess.id,
        repository_id=sess.repository_id,
        title=sess.title,
        created_at=sess.created_at,
        updated_at=sess.updated_at,
        messages=msg_list,
    )

@router.post("/{id}/reindex", response_model=ReindexResponse)
async def reindex_repository(
    id: str,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Trigger re-embedding and re-indexing of all code chunks with active embedding model and dimension.
    """
    stmt = select(Repository).where(Repository.id == id)
    res = await db.execute(stmt)
    repo = res.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    latest_ver = await latest_completed_snapshot(db, repo.id)
    if not latest_ver:
        raise HTTPException(status_code=400, detail="No analyzed version found to reindex")

    provider = get_embedding_provider()
    try:
        count = await reindex_repository_version(latest_ver.id, db, provider=provider)
    except EmbeddingProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return ReindexResponse(
        repository_id=repo.id,
        version_id=latest_ver.id,
        reindexed_chunks=count,
        embedding_model=provider.model_name,
        embedding_dimension=provider.dimension,
        message=f"Successfully reindexed {count} chunks using {provider.model_name} (dim {provider.dimension})",
    )

@router.get("/events/{analysis_run_id}")
async def stream_analysis_events(analysis_run_id: str):
    """SSE endpoint streaming live progress events for an analysis run."""
    return await _stream_run_progress(AnalysisRun, analysis_run_id, "analysis_run_id")


async def _stream_run_progress(
    model: type[AnalysisRun] | type[AuditRun], run_id: str, id_key: str,
) -> StreamingResponse:
    async with AsyncSessionLocal() as session:
        if await session.get(model, run_id, options=[raiseload("*")]) is None:
            raise HTTPException(status_code=404, detail="Run not found")

    async def event_generator():
        queue: asyncio.Queue = asyncio.Queue()

        def listener(data: dict):
            queue.put_nowait(data)

        EventBroker.subscribe(run_id, listener)
        try:
            async with AsyncSessionLocal() as session:
                run = await session.get(model, run_id, options=[raiseload("*")])
                if run is None:
                    return
                latest = run_progress(run, id_key)

            yield f"data: {json.dumps(latest)}\n\n"
            if latest["step"] in ("COMPLETED", "FAILED"):
                return

            while True:
                try:
                    data = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if data["step"] not in ("COMPLETED", "FAILED") and data["progress"] <= latest["progress"]:
                    continue
                latest = data
                yield f"data: {json.dumps(data)}\n\n"
                if data.get("step") in ("COMPLETED", "FAILED"):
                    break
        finally:
            EventBroker.unsubscribe(run_id, listener)

    return StreamingResponse(event_generator(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

# --- Milestone 4 Endpoints: Security & Code Quality Audit ---

@router.post("/{id}/audit", response_model=AuditRunResponse, status_code=status.HTTP_202_ACCEPTED)
async def trigger_repository_audit(
    id: str,
    payload: Optional[AuditTriggerRequest] = None,
    background_tasks: BackgroundTasks = BackgroundTasks(),
    db: AsyncSession = Depends(get_async_session),
):
    """
    Trigger an asynchronous security and code-quality audit against the latest repository version.
    """
    enable_ai = payload.enable_ai_review if payload else False

    stmt = select(Repository).where(Repository.id == id)
    res = await db.execute(stmt)
    repo = res.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    latest_ver = await latest_completed_snapshot(db, repo.id)
    if not latest_ver:
        raise HTTPException(status_code=400, detail="No analyzed repository version found to audit")

    # Create AuditRun
    audit_run = AuditRun(
        repository_version_id=latest_ver.id,
        status="QUEUED",
        current_step="QUEUED",
        progress_percentage=0.0,
        step_details="Audit queued...",
    )
    db.add(audit_run)
    await db.commit()

    async def audit_task(run_id: str, ai_flag: bool):
        async with AsyncSessionLocal() as bg_session:
            await run_audit_pipeline(run_id, bg_session, enable_ai_review=ai_flag)

    background_tasks.add_task(audit_task, audit_run.id, enable_ai)

    return AuditRunResponse(
        audit_run_id=audit_run.id,
        repository_id=repo.id,
        version_id=latest_ver.id,
        status="QUEUED",
        message="Repository security and quality audit dispatched successfully.",
    )

@router.get("/{id}/audit/latest", response_model=AuditSummarySchema)
async def get_latest_audit(
    id: str,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Fetch the latest completed or running audit summary and 5-dimension health scores.
    """
    stmt = select(Repository).where(Repository.id == id)
    res = await db.execute(stmt)
    repo = res.scalar_one_or_none()
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")

    latest_ver = await latest_completed_snapshot(db, repo.id)
    if not latest_ver:
        raise HTTPException(status_code=404, detail="No analyzed repository version found")

    audit = await _latest_snapshot_audit(db, latest_ver.id)
    if not audit:
        raise HTTPException(status_code=404, detail="No audit runs found for this repository")

    # Count findings
    sec_count_stmt = select(func.count(SecurityFinding.id)).where(SecurityFinding.audit_run_id == audit.id)
    sec_res = await db.execute(sec_count_stmt)
    total_sec = sec_res.scalar() or 0

    qual_count_stmt = select(func.count(QualityFinding.id)).where(QualityFinding.audit_run_id == audit.id)
    qual_res = await db.execute(qual_count_stmt)
    total_qual = qual_res.scalar() or 0

    dim_summary = {}
    if audit.summary_metrics_json:
        try:
            dim_summary = json.loads(audit.summary_metrics_json)
        except Exception:
            dim_summary = {}

    return AuditSummarySchema(
        id=audit.id,
        repository_id=repo.id,
        version_id=latest_ver.id,
        status=audit.status,
        current_step=audit.current_step,
        progress_percentage=audit.progress_percentage,
        step_details=audit.step_details,
        error_log=audit.error_log,
        health_score=audit.health_score,
        security_score=audit.security_score,
        maintainability_score=audit.maintainability_score,
        complexity_score=audit.complexity_score,
        coupling_score=audit.coupling_score,
        architecture_score=audit.architecture_score,
        dimensions_summary=dim_summary,
        total_security_findings=total_sec,
        total_quality_findings=total_qual,
        started_at=audit.started_at,
        completed_at=audit.completed_at,
    )

@router.get("/{id}/audit/{audit_id}", response_model=AuditSummarySchema)
async def get_audit_detail(
    id: str,
    audit_id: str,
    db: AsyncSession = Depends(get_async_session),
):
    """
    Fetch specific audit run details by audit_id.
    """
    audit = await _repository_audit(db, id, audit_id)

    sec_count_stmt = select(func.count(SecurityFinding.id)).where(SecurityFinding.audit_run_id == audit.id)
    sec_res = await db.execute(sec_count_stmt)
    total_sec = sec_res.scalar() or 0

    qual_count_stmt = select(func.count(QualityFinding.id)).where(QualityFinding.audit_run_id == audit.id)
    qual_res = await db.execute(qual_count_stmt)
    total_qual = qual_res.scalar() or 0

    dim_summary = {}
    if audit.summary_metrics_json:
        try:
            dim_summary = json.loads(audit.summary_metrics_json)
        except Exception:
            dim_summary = {}

    return AuditSummarySchema(
        id=audit.id,
        repository_id=id,
        version_id=audit.repository_version_id,
        status=audit.status,
        current_step=audit.current_step,
        progress_percentage=audit.progress_percentage,
        step_details=audit.step_details,
        error_log=audit.error_log,
        health_score=audit.health_score,
        security_score=audit.security_score,
        maintainability_score=audit.maintainability_score,
        complexity_score=audit.complexity_score,
        coupling_score=audit.coupling_score,
        architecture_score=audit.architecture_score,
        dimensions_summary=dim_summary,
        total_security_findings=total_sec,
        total_quality_findings=total_qual,
        started_at=audit.started_at,
        completed_at=audit.completed_at,
    )

@router.get("/{id}/security/findings", response_model=List[SecurityFindingSchema])
async def list_security_findings(
    id: str,
    audit_id: Optional[str] = Query(None, description="Filter by specific audit run ID"),
    severity: Optional[str] = Query(None, description="Filter by severity (CRITICAL, HIGH, MEDIUM, LOW, INFO)"),
    category: Optional[str] = Query(None, description="Filter by category (Secrets, SQL Injection, etc.)"),
    detection_source: Optional[str] = Query(None, description="Filter by detection source"),
    confidence_min: Optional[float] = Query(None, ge=0.0, le=1.0, description="Minimum confidence threshold"),
    file_path: Optional[str] = Query(None, description="Filter by file path"),
    q: Optional[str] = Query(None, max_length=200, description="Search title, rule ID, path, or category"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_async_session),
):
    """
    List security findings for a repository with filtering and pagination.
    """
    if audit_id is not None:
        target_audit = await _repository_audit(db, id, audit_id)
    else:
        latest_ver = await latest_completed_snapshot(db, id)
        if not latest_ver:
            return []

        target_audit = await _latest_snapshot_audit(db, latest_ver.id)
        if not target_audit:
            return []

    query = select(SecurityFinding).join(File).where(
        SecurityFinding.audit_run_id == target_audit.id,
        File.repository_version_id == target_audit.repository_version_id,
    )

    if severity:
        query = query.where(SecurityFinding.severity == severity.upper())
    if category:
        query = query.where(SecurityFinding.category == category)
    if detection_source:
        query = query.where(SecurityFinding.detection_source == detection_source.upper())
    if confidence_min is not None:
        query = query.where(SecurityFinding.confidence >= confidence_min)
    if file_path:
        query = query.where(File.path.contains(file_path, autoescape=True))
    if q:
        query = query.where(or_(
            SecurityFinding.title.icontains(q, autoescape=True),
            SecurityFinding.rule_id.icontains(q, autoescape=True),
            File.path.icontains(q, autoescape=True),
            SecurityFinding.category.icontains(q, autoescape=True),
        ))

    query = query.order_by(
        case({"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}, value=SecurityFinding.severity, else_=4),
        desc(SecurityFinding.confidence),
        SecurityFinding.created_at,
        SecurityFinding.id,
    ).offset(offset).limit(limit)

    res = await db.execute(query)
    findings = res.scalars().all()

    results = []
    for f in findings:
        f_path = f.file.path if f.file else ""
        sym_name = f.symbol.name if f.symbol else None

        results.append(
            SecurityFindingSchema(
                id=f.id,
                rule_id=f.rule_id,
                category=f.category,
                severity=f.severity,
                confidence=f.confidence,
                detection_source=f.detection_source,
                file_path=f_path,
                start_line=f.start_line,
                end_line=f.end_line,
                title=f.title,
                description=f.description,
                evidence=f.evidence,
                remediation=f.remediation,
                symbol_name=sym_name,
                graph_reachability_path=f.graph_reachability_path,
                is_ai_assisted=f.is_ai_assisted,
                created_at=f.created_at,
            )
        )

    return results

@router.get("/{id}/quality/findings", response_model=List[QualityFindingSchema])
async def list_quality_findings(
    id: str,
    audit_id: Optional[str] = Query(None, description="Filter by specific audit run ID"),
    metric_name: Optional[str] = Query(None, description="Filter by metric name"),
    severity: Optional[str] = Query(None, description="Filter by severity"),
    file_path: Optional[str] = Query(None, description="Filter by file path"),
    q: Optional[str] = Query(None, max_length=200, description="Search title, rule ID, path, or metric"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_async_session),
):
    """
    List code quality findings for a repository with filtering and pagination.
    """
    if audit_id is not None:
        target_audit = await _repository_audit(db, id, audit_id)
    else:
        latest_ver = await latest_completed_snapshot(db, id)
        if not latest_ver:
            return []

        target_audit = await _latest_snapshot_audit(db, latest_ver.id)
        if not target_audit:
            return []

    query = select(QualityFinding).join(File).where(
        QualityFinding.audit_run_id == target_audit.id,
        File.repository_version_id == target_audit.repository_version_id,
    )

    if metric_name:
        query = query.where(QualityFinding.metric_name == metric_name)
    if severity:
        query = query.where(QualityFinding.severity == severity.upper())
    if file_path:
        query = query.where(File.path.contains(file_path, autoescape=True))
    if q:
        query = query.where(or_(
            QualityFinding.title.icontains(q, autoescape=True),
            QualityFinding.rule_id.icontains(q, autoescape=True),
            File.path.icontains(q, autoescape=True),
            QualityFinding.metric_name.icontains(q, autoescape=True),
        ))

    query = query.order_by(
        case({"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}, value=QualityFinding.severity, else_=4),
        desc(QualityFinding.value),
        QualityFinding.id,
    ).offset(offset).limit(limit)

    res = await db.execute(query)
    findings = res.scalars().all()

    results = []
    for f in findings:
        f_path = f.file.path if f.file else ""
        sym_name = f.symbol.name if f.symbol else None

        results.append(
            QualityFindingSchema(
                id=f.id,
                rule_id=f.rule_id,
                metric_name=f.metric_name,
                title=f.title,
                description=f.description,
                severity=f.severity,
                confidence=f.confidence,
                detection_source=f.detection_source,
                value=f.value,
                threshold=f.threshold,
                file_path=f_path,
                start_line=f.start_line,
                end_line=f.end_line,
                recommendation=f.recommendation,
                symbol_name=sym_name,
                is_ai_assisted=f.is_ai_assisted,
                created_at=f.created_at,
            )
        )

    return results

@router.get("/audit/events/{audit_run_id}")
async def stream_audit_events(audit_run_id: str):
    """SSE endpoint streaming live and persisted progress for an audit run."""
    return await _stream_run_progress(AuditRun, audit_run_id, "audit_run_id")
