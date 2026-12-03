import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from pydantic import SecretStr

from api import main
from api.auth import CurrentUser
from api.chat_modes import cited_answer, manufacturing_answer
from api.model_service import ModelService
from api.voice import live_setup
from retrieval.manufacturing import find_manufacturing_sources


USER = CurrentUser(user_id="employee", email="operator@example.test", username="operator")


class ChatModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_manufacturing_search_bridge_and_grounded_answer_use_gemini(self):
        llm = SimpleNamespace(complete_prompt=AsyncMock(
            side_effect=["synthetic mill pressure", "The synthetic limit is 12 units. [Source 1]"]))
        payload = {"source_file": "synthetic.pdf", "content": "The synthetic limit is 12 units.",
                   "section_title": "Limit", "page_number": 1, "repository": "Plant",
                   "doc_type": "Manual", "chunk_id": "synthetic"}
        request = main.ChatRequest(query="What is the limit?", knowledge_mode="manufacturing")
        with patch("api.chat_modes.find_manufacturing_sources", return_value=[(.9, payload)]) as search:
            answer, citations, _ = await manufacturing_answer(llm, request, object(), lambda: None, include_plant=True)
        self.assertEqual([call.args[0] for call in llm.complete_prompt.await_args_list], ["gemini", "gemini"])
        self.assertEqual(citations[0]["source"], "synthetic.pdf")
        self.assertIn("[Source 1]", answer)
        self.assertTrue(search.call_args.kwargs["include_plant"])

    async def test_gemini_retries_a_temporary_service_error(self):
        service = ModelService()
        service.settings = SimpleNamespace(gemini_api_key=SecretStr("test"), gemini_text_model="gemini-test")
        request = httpx.Request("POST", "https://generativelanguage.googleapis.com")
        model_client = AsyncMock()
        model_client.__aenter__.return_value = model_client
        model_client.post.side_effect = [
            httpx.Response(503, request=request),
            httpx.Response(200, request=request, json={"candidates": [{"content": {"parts": [{"text": "Ready"}]}}]}),
        ]
        with (patch("api.model_service.httpx.AsyncClient", return_value=model_client),
              patch("asyncio.sleep", new_callable=AsyncMock)):
            self.assertEqual(await service.complete_gemini(None, "Answer briefly.", "Say ready."), "Ready")
        self.assertEqual(model_client.post.await_count, 2)

    async def test_general_default_never_retrieves_and_strips_source_markers(self):
        llm = SimpleNamespace(complete_prompt=AsyncMock(return_value="La Luna orbita la Tierra. [Source 1]"))
        with (patch.object(main, "llm_service", llm),
              patch.object(main, "manufacturing_answer", new_callable=AsyncMock) as manufacturing,
              patch.object(main, "_run_chat", new_callable=AsyncMock) as workspace):
            response = await main._configured_chat(main.ChatRequest(query="¿Qué es la Luna?"), USER)
        self.assertEqual(response.answer, "La Luna orbita la Tierra.")
        self.assertEqual(response.answer_mode, "general")
        self.assertEqual(response.citations, [])
        manufacturing.assert_not_awaited()
        workspace.assert_not_awaited()

    async def test_manufacturing_miss_gives_general_content_without_citations(self):
        req = main.ChatRequest(query="Explain lunar eclipses", knowledge_mode="manufacturing")
        with (patch.object(main, "manufacturing_store", Mock()),
              patch.object(main, "hybrid_engine", Mock()),
              patch.object(main, "manufacturing_answer", new=AsyncMock(return_value=(None, [], "lunar eclipses"))) as search,
              patch.object(main, "general_answer", new=AsyncMock(return_value="Earth casts a shadow on the Moon."))):
            response = await main._configured_chat(req, USER)
        self.assertTrue(response.general_fallback)
        self.assertEqual(response.answer_mode, "general")
        self.assertEqual(response.citations, [])
        self.assertFalse(search.await_args.kwargs["include_plant"])

    def test_public_retrieval_filters_plant_records_before_ranking(self):
        store = Mock()
        store.search.return_value = []
        self.assertEqual(find_manufacturing_sources(store, Mock(), "E-204", include_plant=False), [])
        store.search.assert_called_once_with("E-204", top_k=8, filters={"repository": ["Manufacturing"]})

    def test_grounded_citations_include_only_the_references_used(self):
        payload = {"source_file": "Reference", "source_url": "https://www.nist.gov/", "section_title": "Section",
                   "page_number": 0, "repository": "Manufacturing", "doc_type": "Guide", "chunk_id": "ref"}
        answer, citations = cited_answer("Details [Source 2].", [(.9, payload), (.8, payload)])
        self.assertEqual(answer, "Details [Source 1].")
        self.assertEqual([citation["score"] for citation in citations], [.8])

    def test_voice_always_advertises_manufacturing_retrieval(self):
        setup = live_setup()["setup"]
        names = {tool["name"] for tool in setup["tools"][0]["functionDeclarations"]}
        self.assertIn("search_knowledge", names)
        self.assertIn("before any informational answer", setup["systemInstruction"]["parts"][0]["text"])
