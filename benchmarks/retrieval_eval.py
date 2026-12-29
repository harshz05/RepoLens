"""Evaluate RepoLens on a fixed, synthetic repository using a disposable SQLite database."""
import argparse
import asyncio
import json
import os
from statistics import mean

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from packages.code_intel.embeddings.provider import EmbeddingProviderError, get_embedding_provider, validate_vectors
from packages.code_intel.gemini import DEFAULT_CHAT_MODEL
from packages.code_intel.rag.service import CodebaseRAGService
from packages.code_intel.retrieval.hybrid_engine import HybridRetrievalEngine
from packages.db.models import Citation, CodeChunk, Dependency, File, FileContent, Repository, RepositoryVersion, Symbol
from packages.db.session import initialize_database


CORPUS = {
    "authenticate": ("auth/session.py", "Verify signed session token and reject expired credentials."),
    "login": ("api/login.py", "Create session after authenticating a username."),
    "charge": ("billing/payment.py", "Charge the credit card and retain the payment receipt."),
    "refund": ("billing/refund.py", "Reverse a payment by receipt and return funds."),
    "refresh_cache": ("cache/refresh.py", "Invalidate an expired cache entry and reload it."),
    "render_chart": ("ui/chart.py", "Render a bar chart on the dashboard."),
    "rotate_archive": ("storage/archive.py", "Remove backup archives after their retention deadline."),
    "verify_checksum": ("storage/checksum.py", "Compute and compare checksums for uploaded artifacts."),
}
QUESTIONS = (
    ("authenticate", {"authenticate"}, ("authenticate", "login")),
    ("refund", {"refund"}, None),
    ("refresh_cache", {"refresh_cache"}, None),
    ("verify signed session token", {"authenticate", "login"}, ("authenticate", "login")),
    ("reverse payment and return funds", {"refund"}, None),
    ("remove backups after retention deadline", {"rotate_archive"}, None),
)


async def evaluate():
    provider = get_embedding_provider()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        await initialize_database(engine)
        sessions = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        sources = {name: f'def {name}():\n    """{description}"""\n' for name, (_, description) in CORPUS.items()}
        sources["login"] += "    return authenticate()\n"
        lengths = {name: len(source.splitlines()) for name, source in sources.items()}
        vectors = await asyncio.to_thread(provider.embed_documents, [
            (f"{path} | Symbol: {name} (function)", sources[name]) for name, (path, _) in CORPUS.items()
        ])
        validate_vectors(vectors, len(CORPUS), provider.dimension)
        space = dict(embedding_provider=provider.provider_id, embedding_model=provider.model_name,
                     embedding_dimension=provider.dimension)
        async with sessions.begin() as db:
            db.add(Repository(id="eval", name="eval", owner="fixture", github_url="https://github.com/fixture/eval"))
            await db.flush()
            db.add(RepositoryVersion(id="eval-v1", repository_id="eval", branch="main", commit_hash="a" * 40,
                                     status="COMPLETED", **space))
            await db.flush()
            for name, (path, _) in CORPUS.items():
                db.add(File(id=f"file-{name}", repository_version_id="eval-v1", path=path, language="python",
                            line_count=lengths[name], byte_size=len(sources[name]), sha256_hash="a" * 64))
            await db.flush()
            for name in CORPUS:
                db.add(FileContent(file_id=f"file-{name}", content=sources[name]))
                db.add(Symbol(id=name, file_id=f"file-{name}", name=name, fully_qualified_name=name,
                              kind="function", start_line=1, end_line=lengths[name], start_col=0, end_col=0))
            await db.flush()
            for name, vector in zip(CORPUS, vectors, strict=True):
                db.add(CodeChunk(id=f"chunk-{name}", file_id=f"file-{name}", symbol_id=name, symbol_fqn=name,
                                 start_line=1, end_line=lengths[name], language="python", content=sources[name],
                                 token_count=20, embedding=vector, **space))
            db.add(Dependency(id="login-auth", caller_symbol_id="login", callee_symbol_id="authenticate",
                              dependency_type="call", file_id="file-login", line_number=3))
        async with sessions() as db:
            stored = (await db.scalars(select(CodeChunk).order_by(CodeChunk.id))).all()
            assert len(stored) == len(CORPUS)
            assert all(getattr(row, key) == value for row in stored for key, value in space.items())
            validate_vectors([row.embedding for row in stored], len(CORPUS), provider.dimension)
            metrics = {}
            for mode in ("exact", "semantic", "hybrid"):
                scores = []
                contexts = []
                for query, relevant, edge in QUESTIONS:
                    result = await HybridRetrievalEngine.retrieve(db, "eval-v1", query, mode=mode, limit=3,
                                                                  provider=provider, expand_graph_context=True)
                    ids = [item.symbol_id for item in result.chunks]
                    hits = len(set(ids) & relevant)
                    reciprocal = next((1 / rank for rank, item in enumerate(ids, 1) if item in relevant), 0)
                    scores.append((hits / len(relevant), hits / 3, reciprocal))
                    if edge:
                        symbol, caller = edge
                        contexts.append(any(
                            item.symbol_id == symbol and item.graph_context is not None
                            and f"{caller} (function)" in item.graph_context.callers for item in result.chunks
                        ))
                metrics[mode] = {key: round(mean(values), 4) for key, values in zip(
                    ("recall_at_3", "precision_at_3", "mrr_at_3"), zip(*scores), strict=True,
                )}
                metrics[mode]["dependency_evidence"] = [sum(contexts), len(contexts)]
            answer = await CodebaseRAGService.chat(db, "eval", "verify signed session token")
            citations = answer["citations"]
            lines_by_path = {path: lengths[name] for name, (path, _) in CORPUS.items()}
            assert all(
                item["file_path"] in lines_by_path
                and 1 <= item["start_line"] <= item["end_line"] <= lines_by_path[item["file_path"]] for item in citations
            )
            persisted = (await db.scalars(select(Citation).where(Citation.message_id == answer["message_id"]))).all()
            assert len(citations) == len(persisted)
            if provider.provider_id == "gemini" and (answer["generated_by"] != "gemini" or not citations):
                raise RuntimeError(f"Live chat gate failed ({answer['fallback_reason']})")
            assert citations
            return {
                **space, "files": len(CORPUS), "queries": len(QUESTIONS), "metrics": metrics,
                "chat": {"generated_by": answer["generated_by"], "fallback_reason": answer["fallback_reason"],
                         "generation_model": os.getenv("GEMINI_CHAT_MODEL", DEFAULT_CHAT_MODEL)
                         if provider.provider_id == "gemini" else None,
                         "valid_persisted_citations": len(citations),
                         "relevant_citations": sum(item["file_path"] in {"auth/session.py", "api/login.py"}
                                                   for item in citations)},
            }
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="make paid or quota-limited requests to configured Gemini models")
    args = parser.parse_args()
    if args.live and not os.getenv("GEMINI_API_KEY", "").strip():
        parser.exit(2, "Live Gemini evaluation requires an exported GEMINI_API_KEY. No requests were made.\n")
    if not args.live:
        os.environ.pop("GEMINI_API_KEY", None)
    try:
        print(json.dumps(asyncio.run(evaluate()), indent=2))
    except (EmbeddingProviderError, RuntimeError) as exc:
        parser.exit(1, f"Evaluation failed: {exc}\n")


if __name__ == "__main__":
    main()
