import json
from typing import Optional, Dict, Any, List
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from packages.db.models import (
    Repository,
    ChatSession,
    ChatMessage,
    Citation,
)
from packages.db.snapshots import latest_completed_snapshot
from packages.code_intel.retrieval.hybrid_engine import HybridRetrievalEngine
from packages.code_intel.rag.prompt_builder import PromptBuilder
from packages.code_intel.rag.citation_validator import CitationValidator
from packages.code_intel.models import RankedChunk
from packages.code_intel.gemini import GeminiFailure, evidence_ids, generate_text

class CodebaseRAGService:
    """
    End-to-End Grounded Codebase RAG and Conversational Assistant Service.
    Orchestrates Hybrid Retrieval, Prompt XML Fencing, LLM Generation, and Citation Validation.
    """

    @classmethod
    async def chat(
        cls,
        session: AsyncSession,
        repository_id: str,
        message: str,
        chat_session_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        # 1. Fetch repository & latest completed version
        repo_stmt = select(Repository).where(Repository.id == repository_id)
        repo_res = await session.execute(repo_stmt)
        repo = repo_res.scalar_one_or_none()
        if not repo:
            raise ValueError("Repository not found")

        latest_ver = await latest_completed_snapshot(session, repository_id)
        if not latest_ver:
            raise ValueError("No analyzed version found for this repository")

        chat_sess = None
        if chat_session_id is not None:
            sess_stmt = select(ChatSession).where(
                ChatSession.id == chat_session_id,
                ChatSession.repository_id == repository_id,
            )
            chat_sess = await session.scalar(sess_stmt)
            if chat_sess is None:
                raise ValueError("Chat session not found")

        # 2. Execute Hybrid Retrieval
        retrieval_res = await HybridRetrievalEngine.retrieve(
            session=session,
            repository_version_id=latest_ver.id,
            query=message,
            mode="hybrid",
            limit=6,
            expand_graph_context=True,
        )

        # Validate evidence before allowing the model to select it.
        chunks = retrieval_res.chunks
        references = "\n".join(f"[{c.file_path}:{c.start_line}-{c.end_line}]" for c in chunks)
        checked = await CitationValidator.extract_and_validate(
            session, latest_ver.id, references, retrieved_chunks=chunks,
        )
        coordinates = {(item.file_id, item.start_line, item.end_line): item for item in checked}
        # Deduplicate identical source ranges before assigning response-local IDs.
        evidence = {}
        for chunk in chunks:
            key = (chunk.file_id, chunk.start_line, chunk.end_line)
            if key in coordinates:
                evidence.setdefault(key, (chunk, coordinates[key]))
        candidates = list(evidence.values())
        selected = candidates[:3]
        generated_by = "evidence_summary"
        fallback_reason = "no_evidence"
        if candidates:
            try:
                raw = await generate_text(
                    PromptBuilder.build_system_instruction(),
                    PromptBuilder.build_user_prompt(message, [chunk for chunk, _ in candidates]),
                    json_output=True,
                )
                ids = evidence_ids(raw, len(candidates))
            except GeminiFailure as exc:
                fallback_reason = exc.reason
            else:
                selected = [candidates[index - 1] for index in ids]
                generated_by = "gemini" if selected else "evidence_summary"
                fallback_reason = None if selected else "insufficient_evidence"

        verified_citations = [citation for _, citation in selected]
        answer_text = "\n\n".join(
            (f"Indexed symbol `{citation.symbol_name}`" if citation.symbol_name and citation.symbol_name.isidentifier()
             else "Indexed evidence")
            + f" at [{citation.file_path}:{citation.start_line}-{citation.end_line}]."
            for citation in verified_citations
        ) or "I cannot find evidence for this in the analyzed repository."

        # 6. Manage ChatSession
        if not chat_sess:
            first_words = message.strip().split()[:6]
            title = " ".join(first_words) if first_words else "Architectural Chat"
            chat_sess = ChatSession(
                repository_id=repo.id,
                user_id=user_id,
                title=title[:250],
            )
            session.add(chat_sess)
            await session.flush()

        # 7. Persist User & Assistant Messages
        user_msg = ChatMessage(
            chat_session_id=chat_sess.id,
            role="user",
            content=message,
        )
        session.add(user_msg)

        serialized_chunks = [
            {
                "chunk_id": c.chunk_id,
                "file_path": c.file_path,
                "symbol_fqn": c.symbol_fqn,
                "start_line": c.start_line,
                "end_line": c.end_line,
                "score": c.score,
                "match_type": c.match_type,
            }
            for c in retrieval_res.chunks
        ]

        assistant_msg = ChatMessage(
            chat_session_id=chat_sess.id,
            role="assistant",
            content=answer_text,
            retrieved_context_json=json.dumps({
                "chunks": serialized_chunks, "generated_by": generated_by, "fallback_reason": fallback_reason,
            }),
        )
        session.add(assistant_msg)
        await session.flush()

        # 8. Persist Citations
        saved_citations_data = []
        for cit in verified_citations:
            cit_rec = Citation(
                message_id=assistant_msg.id,
                file_id=cit.file_id,
                symbol_id=cit.symbol_id,
                file_path=cit.file_path,
                start_line=cit.start_line,
                end_line=cit.end_line,
                text_snippet=cit.snippet,
                confidence_score=cit.confidence_score,
            )
            session.add(cit_rec)
            saved_citations_data.append({
                "file_path": cit.file_path,
                "start_line": cit.start_line,
                "end_line": cit.end_line,
                "symbol_name": cit.symbol_name,
                "snippet": cit.snippet,
                "confidence_score": cit.confidence_score,
            })

        await session.commit()

        return {
            "session_id": chat_sess.id,
            "version_id": latest_ver.id,
            "message_id": assistant_msg.id,
            "response": answer_text,
            "generated_by": generated_by,
            "fallback_reason": fallback_reason,
            "citations": saved_citations_data,
            "retrieved_chunks": [
                {
                    "chunk_id": c.chunk_id,
                    "file_path": c.file_path,
                    "symbol_fqn": c.symbol_fqn,
                    "kind": c.symbol_kind,
                    "start_line": c.start_line,
                    "end_line": c.end_line,
                    "content": c.content,
                    "score": c.score,
                    "match_type": c.match_type,
                    "graph_context": {
                        "symbol_fqn": c.graph_context.symbol_fqn,
                        "kind": c.graph_context.kind,
                        "callers": c.graph_context.callers,
                        "callees": c.graph_context.callees,
                    } if c.graph_context else None,
                }
                for c in retrieval_res.chunks
            ],
        }

    @classmethod
    async def _generate_llm_response(
        cls,
        system_instruction: str,
        user_prompt: str,
        query: str,
        chunks: List[RankedChunk],
    ) -> str:
        # Impact chat has its own evidence-ID policy and deterministic summary.
        try:
            return await generate_text(system_instruction, user_prompt, json_output=True)
        except GeminiFailure:
            return ""
