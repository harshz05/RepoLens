import asyncio
import heapq
from typing import List, Optional

import numpy as np
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.models import RepositoryVersion, File, Symbol, CodeChunk
from packages.code_intel.models import RankedChunk, EmbeddingVersionMismatchError
from packages.code_intel.embeddings.provider import BaseEmbeddingProvider, get_embedding_provider, validate_vectors

MAX_SEMANTIC_CANDIDATES = 12_000
MAX_SEMANTIC_VALUES = 8_000_000
SEMANTIC_BATCH = 128


class SemanticBudgetExceeded(RuntimeError):
    def __init__(self, budget: int):
        super().__init__(
            f"Semantic search exceeds its {budget:,}-candidate budget. Narrow by file, language or symbol kind, "
            "or use exact search."
        )


class SemanticSearcher:
    """Rank all eligible candidates within a bounded exact cosine search."""

    @classmethod
    async def search(
        cls,
        session: AsyncSession,
        repository_version_id: str,
        query: str,
        provider: Optional[BaseEmbeddingProvider] = None,
        limit: int = 10,
        file_filter: Optional[str] = None,
        language_filter: Optional[str] = None,
        kind_filter: Optional[str] = None,
    ) -> List[RankedChunk]:
        cleaned_query = query.strip()
        if not cleaned_query or limit < 1:
            return []

        active_provider = provider or get_embedding_provider()
        repo_ver = await session.get(RepositoryVersion, repository_version_id)
        candidates = select(CodeChunk.id).join(File, CodeChunk.file_id == File.id).where(
            File.repository_version_id == repository_version_id, CodeChunk.embedding.is_not(None),
        )
        if file_filter:
            candidates = candidates.where(File.path == file_filter)
        if language_filter:
            candidates = candidates.where(File.language == language_filter)
        if kind_filter:
            candidates = candidates.outerjoin(Symbol, and_(
                Symbol.id == CodeChunk.symbol_id, Symbol.file_id == CodeChunk.file_id,
            )).where(or_(CodeChunk.symbol_id.is_(None), Symbol.kind == kind_filter))

        budget = min(MAX_SEMANTIC_CANDIDATES, MAX_SEMANTIC_VALUES // active_provider.dimension)
        count = await session.scalar(select(func.count()).select_from(candidates.limit(budget + 1).subquery()))
        if not count:
            return []
        if count > budget:
            raise SemanticBudgetExceeded(budget)

        expected = (active_provider.provider_id, active_provider.model_name, active_provider.dimension)

        def mismatch() -> EmbeddingVersionMismatchError:
            return EmbeddingVersionMismatchError(
                "Repository embedding provider, model or dimension is unknown or incompatible. Re-indexing required.",
                stored_model=repo_ver.embedding_model if repo_ver else None,
                stored_dim=repo_ver.embedding_dimension if repo_ver else None,
                current_model=active_provider.model_name,
                current_dim=active_provider.dimension,
            )

        if repo_ver is None or (repo_ver.embedding_provider, repo_ver.embedding_model, repo_ver.embedding_dimension) != expected:
            raise mismatch()
        query_vec = await asyncio.to_thread(active_provider.embed_query, cleaned_query)
        validate_vectors([query_vec], 1, active_provider.dimension)
        query_array = np.asarray(query_vec, dtype=np.float64)
        query_norm = np.linalg.norm(query_array)
        heap: list[tuple[float, str]] = []
        stream = await session.stream(candidates.add_columns(
            CodeChunk.embedding, CodeChunk.embedding_provider, CodeChunk.embedding_model, CodeChunk.embedding_dimension,
        ).limit(budget + 1).execution_options(yield_per=SEMANTIC_BATCH))
        seen = 0
        try:
            async for batch in stream.partitions():
                seen += len(batch)
                if seen > budget:
                    raise SemanticBudgetExceeded(budget)
                if any((row[2], row[3], row[4]) != expected or len(row[1]) != expected[2] for row in batch):
                    raise mismatch()
                matrix = np.asarray([row[1] for row in batch], dtype=np.float64)
                dots = np.einsum("ij,j->i", matrix, query_array)
                norms = np.sqrt(np.einsum("ij,ij->i", matrix, matrix))
                scores = np.zeros(len(batch))
                np.divide(dots, norms * query_norm, out=scores, where=(norms >= 1e-12) & (query_norm >= 1e-12))
                for row, score in zip(batch, scores.clip(0, 1), strict=True):
                    item = (float(score), row[0])
                    if len(heap) < limit:
                        heapq.heappush(heap, item)
                    else:
                        heapq.heappushpop(heap, item)
        finally:
            await stream.close()

        if not heap:
            return []
        # Only winners need source text and display metadata.
        winners = (await session.execute(
            select(CodeChunk.id, CodeChunk.file_id, File.path, File.language, CodeChunk.start_line, CodeChunk.end_line,
                   CodeChunk.content, CodeChunk.symbol_id, CodeChunk.symbol_fqn, Symbol.kind, CodeChunk.embedding_model)
            .select_from(CodeChunk)
            .join(File, CodeChunk.file_id == File.id)
            .outerjoin(Symbol, and_(Symbol.id == CodeChunk.symbol_id, Symbol.file_id == CodeChunk.file_id))
            .where(CodeChunk.id.in_([chunk_id for _, chunk_id in heap]),
                   File.repository_version_id == repository_version_id,
                   CodeChunk.embedding_provider == expected[0], CodeChunk.embedding_model == expected[1],
                   CodeChunk.embedding_dimension == expected[2])
        )).all()
        by_id = {row[0]: row for row in winners}
        if len(by_id) != len(heap):
            raise mismatch()
        results = []
        for score, chunk_id in sorted(heap, reverse=True):
            _, file_id, path, language, start, end, content, symbol_id, fqn, kind, model = by_id[chunk_id]
            results.append(RankedChunk(
                chunk_id=chunk_id, file_id=file_id, file_path=path, language=language, start_line=start, end_line=end,
                content=content, score=round(score, 4), match_type="semantic",
                symbol_id=symbol_id, symbol_fqn=fqn, symbol_kind=kind, embedding_model=model,
            ))
        return results
