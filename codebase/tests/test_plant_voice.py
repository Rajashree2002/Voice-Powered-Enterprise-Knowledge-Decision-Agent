import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.auth import CurrentUser, decode_token
from api.plant_actions import OrderDetails, draft_order, submit_order
from api.voice import VoiceSession, explicit_confirmation, preserve_identifiers, router


def operator():
    return CurrentUser(user_id=str(uuid4()), email="operator@example.test",
                       username="operator", access_roles=["PLANT"])


class DraftTests(TestCase):
    def test_draft_is_bound_to_the_operator_and_not_valid_as_an_auth_token(self):
        details = OrderDetails(machine="CNC 2", fault="E-204", priority="high")
        token = draft_order(details, operator())["draft_token"]
        with self.assertRaises(HTTPException) as wrong_user:
            submit_order(token, operator())
        self.assertEqual(wrong_user.exception.status_code, 403)
        with self.assertRaises(HTTPException) as wrong_purpose:
            decode_token(token)
        self.assertEqual(wrong_purpose.exception.status_code, 401)

    def test_confirmation_accepts_a_standalone_yes_in_supported_languages(self):
        for value in ("Yes.", "हाँ।", "ஆம்", "Aama, confirm.", "Haan confirm"):
            with self.subTest(value=value):
                self.assertTrue(explicit_confirmation(value))
        for value in ("don't confirm", "yes but change the machine", "yes?", "", "repeat ‘yes’"):
            with self.subTest(value=value):
                self.assertFalse(explicit_confirmation(value))

    def test_english_bridge_preserves_alarm_and_ticket_identifiers(self):
        translated = preserve_identifiers("Find the CNC spindle alarm E-204", "CNC E-204 on PLANT-DEMO-204")
        self.assertEqual(translated, "Find the CNC spindle alarm E-204 PLANT-DEMO-204")

    def test_authenticated_websocket_relays_ready_only_after_gemini_acknowledges(self):
        app = FastAPI()
        app.include_router(router)

        class Upstream:
            send = AsyncMock()
            recv = AsyncMock(return_value='{"setupComplete":{}}')

            def __aiter__(self):
                return frames([])

        upstream = Upstream()

        @asynccontextmanager
        async def connection(key):
            self.assertEqual(key, "test-key")
            yield upstream

        settings = SimpleNamespace(gemini_api_key=SecretStr("test-key"), gemini_live_model="test-model")
        with (patch("api.voice.live_connection", new=connection),
              patch("api.voice.get_settings", return_value=settings),
              patch("api.voice.get_current_user", new=AsyncMock(return_value=operator()))):
            with TestClient(app).websocket_connect("/voice/live") as socket:
                socket.send_json({"type": "auth", "token": "test-token"})
                self.assertEqual(socket.receive_json(), {"type": "ready"})
        setup = json.loads(upstream.send.await_args.args[0])["setup"]
        self.assertEqual(setup["model"], "models/test-model")
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])


async def frames(messages):
    for message in messages:
        yield json.dumps(message)


class VoiceTurnTests(IsolatedAsyncioTestCase):
    async def test_interruption_does_not_discard_a_new_input_timing_sample(self):
        browser = SimpleNamespace(send_json=AsyncMock())
        session = VoiceSession(browser, frames([
            {"serverContent": {"inputTranscription": {"text": "CNC 2"}}},
            {"serverContent": {"interrupted": True}},
            {"serverContent": {"turnComplete": True}},
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                "data": "AAA=", "mimeType": "audio/pcm;rate=24000",
            }}]}}},
            {"serverContent": {"turnComplete": True}},
        ]), "test")
        await session.google_to_browser()
        output = [call.args[0] for call in browser.send_json.await_args_list]
        self.assertIsNotNone(next(event["latency_ms"] for event in output if event["type"] == "audio"))
        self.assertIsNotNone(output[-1]["latency_ms"])

    async def test_work_order_tool_needs_read_back_and_a_new_confirmation(self):
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()), None, "test")
        session.confirm = AsyncMock(return_value={"order_id": "demo"})
        with patch("api.voice.get_current_user", new=AsyncMock(return_value=operator())):
            session.transcript = "yes"
            self.assertIn("error", await session.call("submit_order", {}))
            session.read_back = True
            session.transcript = "No. Do not confirm."
            self.assertIn("error", await session.call("submit_order", {}))
            session.confirm.assert_not_awaited()
            session.transcript = "ஆமா"
            self.assertEqual(await session.call("submit_order", {}), {"order_id": "demo"})
            session.confirm.assert_awaited_once()

    async def test_turn_complete_without_draft_audio_cannot_enable_confirmation(self):
        browser = SimpleNamespace(send_json=AsyncMock())
        session = VoiceSession(browser, frames([{"serverContent": {"turnComplete": True}}]), "test")
        session.pending = {"machine": "CNC 2"}
        await session.google_to_browser()
        self.assertFalse(session.read_back)
        session.upstream = frames([
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                "data": "AAA=", "mimeType": "audio/pcm;rate=24000",
            }}]}}},
            {"serverContent": {"turnComplete": True}},
        ])
        await session.google_to_browser()
        self.assertTrue(session.read_back)
        browser.send_json.assert_awaited_with({"type": "draft_ready"})

    async def test_voice_tool_budget_is_four_calls_per_turn(self):
        calls = [{"id": str(index), "name": "check_spares", "args": {"query": "sensor"}} for index in range(5)]
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()),
                               frames([{"toolCall": {"functionCalls": calls}}]), "test")
        session.call = AsyncMock(return_value={"spares": []})
        session.send = AsyncMock()
        await session.google_to_browser()
        self.assertEqual(session.call.await_count, 4)
        responses = session.send.await_args.args[0]["toolResponse"]["functionResponses"]
        self.assertIn("error", responses[4]["response"])
