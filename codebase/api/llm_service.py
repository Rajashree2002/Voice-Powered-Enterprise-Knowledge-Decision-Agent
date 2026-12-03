"""
api/llm_service.py  —  Context Builder + LLM Response Generation

Builds the token-budgeted context window and calls Gemini for generation.
Handles:
  - Max 8 chunks, max 3 per document
  - Citation attachment
  - Low confidence → clarification question (no LLM call)
  - Streaming via generator for SSE
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import AsyncGenerator, Dict, List, Optional

import tiktoken

from api.guardrails import (check_input, check_output, safe_history, GuardrailViolation,
                            OUTPUT_MESSAGE, INPUT_MESSAGE, SAFETY_INSTRUCTIONS)
from retrieval.hybrid_engine import RetrievalResult, RetrievedChunk

logger = logging.getLogger(__name__)

_tokenizer = tiktoken.get_encoding("cl100k_base")


def count_tokens(text: str) -> int:
    return len(_tokenizer.encode(text))


@dataclass
class Citation:
    source_file: str
    section_title: str
    page_number: int
    chunk_id: str
    score: float


@dataclass
class LLMResponse:
    answer: str
    citations: List[Citation]
    confidence: float
    chunks_used: int
    low_confidence: bool
    clarification_question: Optional[str] = None


# ── System prompt ──────────────────────────────────────────────────────────────
_SYSTEM_PROMPT = """You are the Enterprise Knowledge Copilot, an intelligent assistant for internal enterprise queries.

RULES:
1. Answer ONLY from the provided context chunks. Do not use outside knowledge.
2. If the context doesn't contain enough information, say so clearly.
3. Always cite your sources using [Source N] notation.
4. Be concise and professional. Use bullet points for step-by-step instructions.
5. For IT issues, include actionable steps when available.
6. Never guess or hallucinate. If unsure, say "Based on available documentation..."
7. Cite documents only when they support a factual answer. If the requested information
   is absent, give a brief explanation without [Source N] markers or a Sources footer.
8. Detect the language on each turn. Reply in the latest user's language, script and code-switching style.
   Honor an explicit language request. Use prior turns for context without inheriting their language.

FORMAT:
- Lead with the direct answer
- Use bullet points for lists/steps
- Add citations inline: "According to [Source 1]..."
- End with: "📎 Sources: [list source files]"
"""

_CLARIFICATION_TEMPLATES = [
    "I couldn't find confident information for that query. Could you be more specific? For example:\n- Which department or system are you asking about?\n- Is this related to a specific process or tool?\n- Do you have a ticket or incident number?",
    "I found some partial matches but need more context. Could you clarify:\n- What specific problem are you trying to solve?\n- What system or service is involved?\n- Is this urgent or blocking you?",
]

_SYSTEM_PROMPT += SAFETY_INSTRUCTIONS


def build_context(
    chunks: List[RetrievedChunk],
    max_tokens: int = 4096,
    max_per_doc: int = 3,
) -> tuple[str, List[Citation]]:
    """
    Build LLM context from retrieved chunks.
    Rules: max 8 chunks, max 3 per document, token budget.
    Returns (context_text, citations).
    """
    doc_count: Dict[str, int] = defaultdict(int)
    selected: List[RetrievedChunk] = []
    used_tokens = 0
    citations: List[Citation] = []

    for chunk in sorted(chunks, key=lambda c: c.final_score, reverse=True):
        if len(selected) >= 8:
            break
        if doc_count[chunk.source_file] >= max_per_doc:
            continue
        chunk_tokens = count_tokens(chunk.content)
        if used_tokens + chunk_tokens > max_tokens:
            continue

        selected.append(chunk)
        doc_count[chunk.source_file] += 1
        used_tokens += chunk_tokens

    # Build context string with source labels
    context_parts = []
    for i, chunk in enumerate(selected, start=1):
        source_label = (
            f"[Source {i}] {chunk.source_file.split('/')[-1]} "
            f"| {chunk.section_title} | Page {chunk.page_number}"
        )
        context_parts.append(f"{source_label}\n{chunk.content}")
        citations.append(Citation(
            source_file=chunk.source_file,
            section_title=chunk.section_title,
            page_number=chunk.page_number,
            chunk_id=chunk.chunk_id,
            score=round(chunk.final_score, 4),
        ))

    return "\n\n---\n\n".join(context_parts), citations


class LLMService:
    """Gemini-backed generation with citation and safety checks."""

    async def generate(
        self,
        query: str,
        retrieval_result: RetrievalResult,
        chat_history: Optional[List[Dict]] = None,
    ) -> LLMResponse:
        """Non-streaming generation."""
        check_input(query)
        chunks = list(retrieval_result.chunks)

        # Low confidence → clarification, no LLM call
        if retrieval_result.low_confidence or len(chunks) < 1:
            q_idx = hash(query) % len(_CLARIFICATION_TEMPLATES)
            return LLMResponse(
                answer=_CLARIFICATION_TEMPLATES[q_idx],
                citations=[],
                confidence=retrieval_result.confidence,
                chunks_used=0,
                low_confidence=True,
                clarification_question=_CLARIFICATION_TEMPLATES[q_idx],
            )

        context, citations = build_context(chunks)
        prompt = self._build_prompt(query, context, chat_history)

        answer = await self.complete_prompt("gemini", None, _SYSTEM_PROMPT, prompt)
        return LLMResponse(
            answer=answer,
            citations=citations,
            confidence=retrieval_result.confidence,
            chunks_used=len(citations),
            low_confidence=retrieval_result.low_confidence,
        )

    async def stream_generate(
        self,
        query: str,
        retrieval_result: RetrievalResult,
        chat_history: Optional[List[Dict]] = None,
    ) -> AsyncGenerator[str, None]:
        """
        Streaming generation. Yields SSE-compatible chunks.
        Usage: async for token in llm.stream_generate(...): send_sse(token)
        """
        # Buffer the entire answer before releasing any text. Otherwise a slur
        # split across token boundaries could reach the browser before checking.
        try:
            result = await self.generate(query, retrieval_result, chat_history)
            check_output([result.answer, [c.__dict__ for c in result.citations]])
            yield json.dumps({"type": "citations", "citations": [
                {"source": c.source_file.split('/')[-1], "section": c.section_title,
                 "page": c.page_number, "score": c.score} for c in result.citations],
                "confidence": round(result.confidence, 3)})
            yield json.dumps({"type": "clarification" if result.low_confidence else "token", "text": result.answer})
            yield json.dumps({"type": "done", "confidence": round(result.confidence, 3)})
        except GuardrailViolation as violation:
            yield json.dumps({"type": "token", "text": INPUT_MESSAGE if violation.stage == 'input' else OUTPUT_MESSAGE,
                              "guardrail": {"blocked": True, "stage": violation.stage, "category": violation.category}})
            yield json.dumps({"type": "done", "confidence": 0})
        except Exception as e:
            logger.warning("Gemini response unavailable (%s)", type(e).__name__)
            yield json.dumps({"type": "error", "text": "Gemini is temporarily unavailable."})

    def _build_prompt(
        self,
        query: str,
        context: str,
        chat_history: Optional[List[Dict]] = None,
    ) -> str:
        """Build the full prompt with optional chat history."""
        history_text = ""
        if chat_history:
            last_turns = safe_history(chat_history)[-4:]
            history_parts = []
            for msg in last_turns:
                role = "User" if msg["role"] == "user" else "Assistant"
                history_parts.append(f"{role}: {msg['content'][:300]}")
            history_text = "\n".join(history_parts) + "\n\n"

        return (
            f"{history_text}"
            f"CONTEXT FROM KNOWLEDGE BASE:\n"
            f"{context}\n\n"
            f"---\n"
            f"USER QUESTION: {query}\n\n"
            f"Answer based only on the context above. Include [Source N] citations."
        )

    async def complete_prompt(self, provider: str, model: Optional[str], system: str, prompt: str,
                              *, max_tokens: Optional[int] = None) -> str:
        from api.model_service import model_service

        await model_service.validate(provider, model)
        answer = await model_service.complete_gemini(model, system, prompt, max_tokens=max_tokens or 1024)
        check_output(answer)
        return answer

    async def generate_from_context(
        self,
        query: str,
        context: str,
        citations: List[Dict],
        is_low_confidence: bool,
        chat_history: Optional[List[Dict]] = None,
        provider: str = "gemini",
        model: Optional[str] = None,
    ) -> Dict:
        """
        Called by the new pipeline after Context Builder has assembled the window.
        context : pre-built context text with [Source N] labels
        citations: list of citation dicts from BuiltContext
        """
        check_input(query)
        if is_low_confidence or not context.strip():
            from api.llm_service import _CLARIFICATION_TEMPLATES
            import random
            msg = random.choice(_CLARIFICATION_TEMPLATES)
            return {"answer": msg, "low_confidence": True}

        prompt = self._build_prompt(query, context, chat_history)
        answer = await self.complete_prompt(provider, model, _SYSTEM_PROMPT, prompt)
        return {"answer": answer, "low_confidence": False}
