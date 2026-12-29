import heapq
import re

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.code_intel.models import RankedChunk
from packages.db.models import CodeChunk, File, Symbol


class KeywordSearcher:
    """Rank scoped literal token matches using content and qualified names."""

    @classmethod
    async def search(
        cls,
        session: AsyncSession,
        repository_version_id: str,
        query: str,
        limit: int = 10,
        file_filter: str | None = None,
        language_filter: str | None = None,
        kind_filter: str | None = None,
    ) -> list[RankedChunk]:
        query = query.strip()
        if not query or limit < 1:
            return []

        query_lower = query.lower()
        tokens = [token.lower() for token in re.findall(r"\w+", query) if len(token) > 2] or [query_lower]
        predicates = [
            column.ilike(f"%{token}%")
            for token in tokens[:5]
            for column in (CodeChunk.content, CodeChunk.symbol_fqn)
        ]
        candidates = (
            select(CodeChunk.id, CodeChunk.content, CodeChunk.symbol_fqn)
            .join(File, File.id == CodeChunk.file_id)
            .where(File.repository_version_id == repository_version_id, or_(*predicates))
        )
        if file_filter:
            candidates = candidates.where(File.path == file_filter)
        if language_filter:
            candidates = candidates.where(File.language == language_filter)

        # Score all candidates as before, retaining only IDs and scores for the best results.
        heap: list[tuple[float, str]] = []
        stream = await session.stream(candidates.execution_options(yield_per=128))
        try:
            async for batch in stream.partitions():
                for chunk_id, content, fqn in batch:
                    content, fqn = content.lower(), (fqn or "").lower()
                    hits = sum(token in content or token in fqn for token in tokens)
                    bonus = 0.4 if query_lower in content or query_lower in fqn else 0.0
                    item = (min(1.0, hits / len(tokens) * 0.6 + bonus), chunk_id)
                    if len(heap) < limit:
                        heapq.heappush(heap, item)
                    else:
                        heapq.heappushpop(heap, item)
        finally:
            await stream.close()
        if not heap:
            return []

        winners = (
            select(CodeChunk.id.label("chunk_id"), File.id.label("file_id"), File.path.label("file_path"),
                   File.language, CodeChunk.start_line, CodeChunk.end_line, CodeChunk.content,
                   CodeChunk.symbol_id, CodeChunk.symbol_fqn, Symbol.kind.label("symbol_kind"), CodeChunk.embedding_model)
            .select_from(CodeChunk)
            .join(File, File.id == CodeChunk.file_id)
            .outerjoin(Symbol, (Symbol.id == CodeChunk.symbol_id) & (Symbol.file_id == CodeChunk.file_id))
            .where(File.repository_version_id == repository_version_id, CodeChunk.id.in_([cid for _, cid in heap]))
        )
        by_id = {row.chunk_id: row for row in (await session.execute(winners)).mappings()}
        return [
            RankedChunk(**by_id[cid], score=round(score, 4), match_type="keyword")
            for score, cid in sorted(heap, reverse=True) if cid in by_id
        ]
