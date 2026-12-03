import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException
from pydantic import SecretStr

from api.model_service import ModelService


class ModelServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = ModelService()
        self.service.settings = self.service.settings.model_copy(update={
            "gemini_api_key": SecretStr("test-key"), "gemini_text_model": "gemini-3.1-flash-lite",
            "gemini_alternate_models": "gemini-2.5-flash",
        })

    async def test_catalog_contains_only_configured_gemini_text_models(self):
        catalog = await self.service.list_models()
        self.assertEqual(catalog["default_model"], "gemini-3.1-flash-lite")
        self.assertEqual(
            [(model["provider"], model["id"]) for model in catalog["models"]],
            [("gemini", "gemini-3.1-flash-lite"), ("gemini", "gemini-2.5-flash")],
        )

    async def test_rejects_unknown_model_and_other_provider(self):
        for provider, model in (("gemini", "gemini-unknown"), ("retired", None)):
            with self.assertRaises(HTTPException) as error:
                await self.service.validate(provider, model)
            self.assertEqual(error.exception.status_code, 400)

    async def test_selected_model_is_used_and_hidden_thoughts_are_excluded(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = httpx.Response(200, request=httpx.Request("POST", "https://test"), json={
            "candidates": [{"content": {"parts": [{"thought": True, "text": "private"}, {"text": "Answer"}]}}]
        })
        with patch("api.model_service.httpx.AsyncClient", return_value=client):
            answer = await self.service.complete_gemini("gemini-2.5-flash", "system", "question", max_tokens=120)
        self.assertEqual(answer, "Answer")
        call = client.post.await_args
        self.assertTrue(call.args[0].endswith("/gemini-2.5-flash:generateContent"))
        self.assertEqual(call.kwargs["json"]["generationConfig"]["maxOutputTokens"], 120)
        self.assertEqual(call.kwargs["headers"], {"x-goog-api-key": "test-key"})

    async def test_quota_error_does_not_retry_or_expose_upstream_body(self):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.post.return_value = httpx.Response(429, json={"error": "private upstream details"})
        with patch("api.model_service.httpx.AsyncClient", return_value=client):
            with self.assertRaises(HTTPException) as error:
                await self.service.complete_gemini(None, "", "question")
        self.assertEqual(error.exception.status_code, 429)
        self.assertNotIn("private", error.exception.detail)
        client.post.assert_awaited_once()
