import math
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from packages.db.session import init_db, AsyncSessionLocal
from apps.api.app.main import app
from packages.db.models import Repository, RepositoryVersion, File, Symbol, CodeChunk, Dependency
from packages.code_intel.embeddings.provider import DeterministicLocalEmbeddingProvider
from packages.code_intel.retrieval.exact_matcher import ExactMatcher
from packages.code_intel.retrieval import semantic_search
from packages.code_intel.retrieval.semantic_search import SemanticSearcher, SemanticBudgetExceeded
from packages.code_intel.retrieval.keyword_search import KeywordSearcher
from packages.code_intel.retrieval.hybrid_engine import HybridRetrievalEngine

@pytest.mark.asyncio
async def test_multi_signal_retrieval_and_hybrid_rrf(monkeypatch):
    await init_db()
    suffix = uuid.uuid4().hex[:8]
    provider = DeterministicLocalEmbeddingProvider(dimension=768)

    async with AsyncSessionLocal() as session:
        repo = Repository(
            github_url=f"https://github.com/repolens/test-retrieval-{suffix}",
            owner=f"repolens_{suffix}",
            name=f"test-retrieval-{suffix}",
            default_branch="main",
        )
        session.add(repo)
        await session.flush()

        ver = RepositoryVersion(
            repository_id=repo.id,
            commit_hash="retrieval123",
            branch="main",
            status="COMPLETED",
            embedding_model=provider.model_name,
            embedding_dimension=768,
            embedding_provider=provider.provider_id,
        )
        session.add(ver)
        await session.flush()

        # 1. File & Symbols for Auth
        file_auth = File(
            repository_version_id=ver.id,
            path="services/auth_service.py",
            language="python",
            line_count=40,
            byte_size=1000,
            sha256_hash="hash1",
        )
        session.add(file_auth)
        await session.flush()

        sym_auth = Symbol(
            file_id=file_auth.id,
            name="AuthService",
            fully_qualified_name="services.auth_service.AuthService",
            kind="class",
            start_line=5,
            end_line=35,
            start_col=0,
            end_col=20,
            signature="class AuthService:",
            docstring="Handles JWT authentication and token verification.",
        )
        session.add(sym_auth)
        await session.flush()

        chunk_auth_content = "class AuthService:\n    def verify_jwt_token(self, token: str) -> bool:\n        '''Verify token.'''\n        return len(token) > 10"
        chunk_auth = CodeChunk(
            file_id=file_auth.id,
            symbol_id=sym_auth.id,
            symbol_fqn=sym_auth.fully_qualified_name,
            language="python",
            start_line=5,
            end_line=35,
            content=chunk_auth_content,
            token_count=30,
            embedding_model=provider.model_name,
            embedding_dimension=provider.dimension,
            embedding_provider=provider.provider_id,
            embedding=provider.embed_document("services/auth_service.py | Symbol: AuthService", chunk_auth_content),
        )
        session.add(chunk_auth)

        # 2. File & Symbols for Billing
        file_bill = File(
            repository_version_id=ver.id,
            path="services/billing_service.py",
            language="python",
            line_count=50,
            byte_size=1200,
            sha256_hash="hash2",
        )
        session.add(file_bill)
        await session.flush()

        sym_bill = Symbol(
            file_id=file_bill.id,
            name="process_payment",
            fully_qualified_name="services.billing_service.process_payment",
            kind="function",
            start_line=10,
            end_line=45,
            start_col=0,
            end_col=30,
            signature="def process_payment(amount: float) -> bool:",
            docstring="Process credit card billing transaction.",
        )
        session.add(sym_bill)
        await session.flush()

        chunk_bill_content = "def process_payment(amount: float) -> bool:\n    '''Process credit card billing transaction.'''\n    return amount > 0"
        chunk_bill = CodeChunk(
            file_id=file_bill.id,
            symbol_id=sym_bill.id,
            symbol_fqn=sym_bill.fully_qualified_name,
            language="python",
            start_line=10,
            end_line=45,
            content=chunk_bill_content,
            token_count=25,
            embedding_model=provider.model_name,
            embedding_dimension=provider.dimension,
            embedding_provider=provider.provider_id,
            embedding=provider.embed_document("services/billing_service.py | Func: process_payment", chunk_bill_content),
        )
        session.add(chunk_bill)
        session.add(Dependency(file_id=file_bill.id, caller_symbol_id=sym_bill.id,
                               callee_symbol_id=sym_auth.id, dependency_type="call", line_number=12))
        await session.commit()

        # Test Signal 1: Exact Matcher
        statements = []

        def record(_, __, statement, *args):
            statements.append(statement)

        engine = session.bind.sync_engine
        event.listen(engine, "before_cursor_execute", record)
        try:
            exact_res = await ExactMatcher.match(session, ver.id, "AuthService")
            exact_statements = statements[:]
            statements.clear()
            kw_res = await KeywordSearcher.search(session, ver.id, "verify_jwt_token")
            keyword_statements = statements[:]
        finally:
            event.remove(engine, "before_cursor_execute", record)
        assert len(exact_statements) == len(keyword_statements) == 2
        assert all("code_chunks.embedding," not in sql for sql in exact_statements + keyword_statements)
        assert len(exact_res) == 1
        assert exact_res[0].symbol_fqn == "services.auth_service.AuthService"
        assert exact_res[0].match_type == "exact"
        file_result = await ExactMatcher.match(session, ver.id, "billing_service.py", language_filter="python")
        assert [(hit.chunk_id, hit.symbol_kind) for hit in file_result] == [(chunk_bill.id, "file_match")]
        assert await ExactMatcher.match(session, ver.id, "AuthService", file_filter=file_bill.path) == []

        # Test Signal 2: Semantic Searcher
        monkeypatch.setattr(semantic_search, "SEMANTIC_BATCH", 1)
        semantic_query = "credit card payment transaction"
        sem_res = await SemanticSearcher.search(
            session=session,
            repository_version_id=ver.id,
            query=semantic_query,
            provider=provider,
        )
        query_vector = provider.embed_query(semantic_query)
        expected = []
        for chunk in (chunk_auth, chunk_bill):
            dot = math.fsum(a * b for a, b in zip(query_vector, chunk.embedding, strict=True))
            cosine = dot / (math.hypot(*query_vector) * math.hypot(*chunk.embedding))
            expected.append((max(0.0, min(1.0, cosine)), chunk.id))
        expected.sort(reverse=True)
        assert [(hit.score, hit.chunk_id) for hit in sem_res] == [
            (round(score, 4), chunk_id) for score, chunk_id in expected
        ]
        assert sem_res[0].symbol_fqn == "services.billing_service.process_payment"
        top_only = await SemanticSearcher.search(session, ver.id, semantic_query, provider=provider, limit=1)
        assert [hit.chunk_id for hit in top_only] == [expected[0][1]]

        # Test Signal 3: Keyword Searcher
        assert len(kw_res) >= 1
        assert kw_res[0].symbol_fqn == "services.auth_service.AuthService"

        # Test Hybrid Engine with Reciprocal Rank Fusion
        hybrid_res = await HybridRetrievalEngine.retrieve(
            session=session,
            repository_version_id=ver.id,
            query="AuthService token verification",
            mode="hybrid",
            provider=provider,
        )
        assert hybrid_res.total_results >= 1
        top_hit = hybrid_res.chunks[0]
        assert top_hit.symbol_fqn == "services.auth_service.AuthService"
        assert top_hit.score > 0.0
        assert top_hit.graph_context.callers == ["services.billing_service.process_payment (function)"]

        # Test Filtering by language
        filtered_res = await HybridRetrievalEngine.retrieve(
            session=session,
            repository_version_id=ver.id,
            query="process_payment",
            mode="hybrid",
            language_filter="typescript",  # Should find nothing since both are python
            provider=provider,
        )
        assert filtered_res.total_results == 0

        monkeypatch.setattr(semantic_search, "MAX_SEMANTIC_CANDIDATES", 1)
        with pytest.raises(SemanticBudgetExceeded, match="Narrow"):
            await SemanticSearcher.search(session, ver.id, "payment", provider=provider)
        filtered = await SemanticSearcher.search(
            session, ver.id, "payment", provider=provider, file_filter=file_bill.path,
        )
        assert [hit.chunk_id for hit in filtered] == [chunk_bill.id]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(f"/api/v1/repositories/{repo.id}/search", json={
                "query": "payment", "mode": "semantic",
            })
        assert response.status_code == 422
        assert "candidate budget" in response.json()["detail"]
        assert set(response.json()) == {"detail"}
