from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.code_intel.models import RankedChunk
from packages.db.models import CodeChunk, File, Symbol


class ExactMatcher:
    """Resolve symbol identifiers and file paths within the requested snapshot."""

    @classmethod
    async def match(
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

        scope = [File.repository_version_id == repository_version_id]
        if file_filter:
            scope.append(File.path == file_filter)
        if language_filter:
            scope.append(File.language == language_filter)

        evidence = (
            CodeChunk.id.label("chunk_id"), File.id.label("file_id"), File.path.label("file_path"),
            File.language, CodeChunk.start_line, CodeChunk.end_line, CodeChunk.content,
            CodeChunk.embedding_model,
        )
        identifier = or_(Symbol.name == query, Symbol.fully_qualified_name == query)
        score = case((identifier, 1.0), else_=0.85).label("score")
        symbols = (
            select(*evidence, Symbol.id.label("symbol_id"), Symbol.fully_qualified_name.label("symbol_fqn"),
                   Symbol.kind.label("symbol_kind"), score)
            .select_from(CodeChunk)
            .join(Symbol, (Symbol.id == CodeChunk.symbol_id) & (Symbol.file_id == CodeChunk.file_id))
            .join(File, File.id == Symbol.file_id)
            .where(*scope, or_(identifier, Symbol.name.ilike(f"%{query}%"),
                               Symbol.fully_qualified_name.endswith(f".{query}")))
        )
        if kind_filter:
            symbols = symbols.where(Symbol.kind == kind_filter)
        symbols = symbols.order_by(score.desc(), File.path, CodeChunk.start_line, CodeChunk.id).limit(limit)
        results = [RankedChunk(**row, match_type="exact") for row in (await session.execute(symbols)).mappings()]
        if len(results) == limit:
            return results

        # File-path matches retain the first three chunks per file, including non-symbol chunks.
        paths = (
            select(*evidence, CodeChunk.symbol_id, CodeChunk.symbol_fqn,
                   func.row_number().over(partition_by=File.id, order_by=(CodeChunk.start_line, CodeChunk.id)).label("position"))
            .select_from(CodeChunk)
            .join(File, File.id == CodeChunk.file_id)
            .where(*scope, or_(File.path == query, File.path.endswith(f"/{query}", autoescape=True)))
            .subquery()
        )
        fallback = select(*(column for column in paths.c if column.key != "position")).where(paths.c.position <= 3)
        if results:
            fallback = fallback.where(paths.c.chunk_id.not_in([item.chunk_id for item in results]))
        fallback = fallback.order_by(paths.c.file_path, paths.c.position).limit(limit - len(results))
        results.extend(
            RankedChunk(**row, match_type="exact", score=0.9, symbol_kind="file_match")
            for row in (await session.execute(fallback)).mappings()
        )
        return results
