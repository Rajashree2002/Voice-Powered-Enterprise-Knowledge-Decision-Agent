import json
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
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
from api.voice_media import VoiceRecording, page_image, router as voice_media_router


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
        with (TemporaryDirectory() as archive,
              patch("api.voice_media.get_settings", return_value=SimpleNamespace(voice_sessions_dir=archive)),
              patch("api.voice.live_connection", new=connection),
              patch("api.voice.get_settings", return_value=settings),
              patch("api.voice.get_current_user", new=AsyncMock(return_value=operator()))):
            with TestClient(app).websocket_connect("/voice/live") as socket:
                socket.send_json({"type": "auth", "token": "test-token"})
                ready = socket.receive_json()
                self.assertEqual(ready["type"], "ready")
                self.assertTrue(ready["session_id"])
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
            {"toolCall": {"functionCalls": [{"id": "1", "name": "search_knowledge", "args": {"query": "CNC 2"}}]}},
            {"serverContent": {"modelTurn": {"parts": [{"inlineData": {
                "data": "AAA=", "mimeType": "audio/pcm;rate=24000",
            }}]}}},
            {"serverContent": {"turnComplete": True}},
        ]), "test")
        session.call = AsyncMock(return_value={"answer": "Use the manual."})
        session.send = AsyncMock()
        await session.google_to_browser()
        output = [call.args[0] for call in browser.send_json.await_args_list]
        self.assertIsNotNone(next(event["latency_ms"] for event in output if event["type"] == "audio"))
        self.assertIsNotNone(output[-1]["latency_ms"])

    async def test_work_order_tool_needs_read_back_and_a_new_confirmation(self):
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()), None, "test")
        session.confirm = AsyncMock(return_value={"order_id": "demo"})
        session.pending = {"kind": "work_order"}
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
        session.output_allowed = True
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

    async def test_greeting_only_after_initial_silence(self):
        session = VoiceSession(SimpleNamespace(), None, "test")
        session.send = AsyncMock()
        with patch("api.voice.GREETING_DELAY", .01):
            await session.greet_if_silent()
            self.assertIn("in English", session.send.await_args.args[0]["realtimeInput"]["text"])
            session.send.reset_mock()
            session.heard_user.set()
            await session.greet_if_silent()
        session.send.assert_not_awaited()

    async def test_unanswered_microphone_turn_recovers_through_gemini_speech(self):
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()), None, "test")
        session.mic_turn = 1
        session.send = AsyncMock()
        session.answer_question = AsyncMock(return_value={"answer": "See the spindle manual."})
        with (patch("api.voice.asyncio.sleep", new_callable=AsyncMock),
              patch("api.voice.recover_transcript", return_value=("Spindle alarm E-204", "en")) as recover,
              patch("api.voice.get_current_user", new=AsyncMock(return_value=operator()))):
            await session.recover_turn(1, b"\x00\x00")
            await session.recover_turn(1, b"\x00\x00")
        recover.assert_called_once()
        session.answer_question.assert_awaited_once()
        self.assertEqual(session.transcript, "Spindle alarm E-204")
        self.assertIn("English", session.send.await_args.args[0]["realtimeInput"]["text"])
        self.assertIn("See the spindle manual.", session.send.await_args.args[0]["realtimeInput"]["text"])

    async def test_outside_scope_never_retrieves_or_answers_from_external_knowledge(self):
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()), None, "test")
        session.transcript = "Why does the Moon change shape?"
        llm = SimpleNamespace(complete_prompt=AsyncMock(return_value="OUT_OF_SCOPE"))
        with (patch("api.main.llm_service", llm),
              patch("api.chat_modes.manufacturing_answer", new_callable=AsyncMock) as search):
            self.assertTrue((await session.answer_question(operator()))["out_of_scope"])
            search.assert_not_awaited()
        self.assertEqual(llm.complete_prompt.await_count, 1)

    async def test_external_knowledge_requires_a_manufacturing_rag_miss(self):
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()), None, "test")
        session.transcript = "What is a lathe?"
        llm = SimpleNamespace(complete_prompt=AsyncMock(side_effect=["MANUFACTURING", "General workshop guidance."]))
        with (patch("api.main.llm_service", llm),
              patch("api.main.manufacturing_store", object()),
              patch("api.main.hybrid_engine", SimpleNamespace(_get_reranker=object())),
              patch("api.chat_modes.manufacturing_answer", new=AsyncMock(return_value=(None, [], "lathe"))) as search):
            result = await session.answer_question(operator())
        search.assert_awaited_once()
        self.assertTrue(result["external_knowledge"])
        self.assertEqual(llm.complete_prompt.await_count, 2)

    async def test_grounded_voice_answer_keeps_its_sources_without_external_knowledge(self):
        browser = SimpleNamespace(send_json=AsyncMock())
        session = VoiceSession(browser, None, "test")
        session.transcript = "What does the lathe manual say?"
        llm = SimpleNamespace(complete_prompt=AsyncMock(return_value="MANUFACTURING"))
        citation = {"source": "Machine Manual.pdf", "page": 2, "score": .9}
        reference = {"doc_id": "demo", "source": citation["source"], "page": 2}
        with (patch("api.main.llm_service", llm),
              patch("api.main.manufacturing_store", object()),
              patch("api.main.hybrid_engine", SimpleNamespace(_get_reranker=object())),
              patch("api.chat_modes.manufacturing_answer",
                    new=AsyncMock(return_value=("See the manual. [Source 1]", [citation], "lathe"))),
              patch("api.voice.citation_images", new=AsyncMock(return_value=[reference]))):
            result = await session.answer_question(operator())
        self.assertEqual(result["sources"], [{"number": 1, "source": citation["source"], "page": 2}])
        self.assertEqual(browser.send_json.await_args.args[0]["images"], [reference])
        self.assertEqual(llm.complete_prompt.await_count, 1)


class VoiceMediaTests(TestCase):
    def test_saved_recordings_have_no_http_listing_or_download(self):
        app = FastAPI()
        app.include_router(voice_media_router)
        with TestClient(app) as client:
            self.assertEqual(client.get("/voice/recordings").status_code, 404)
            for kind in ("operator", "assistant", "transcript"):
                self.assertEqual(client.get(f"/voice/recordings/{uuid4()}/{kind}").status_code, 404)

    def test_recording_persists_two_playable_tracks_and_timestamped_transcript(self):
        import wave

        user, session_id = operator(), uuid4()
        with (TemporaryDirectory() as archive,
              patch("api.voice_media.get_settings", return_value=SimpleNamespace(voice_sessions_dir=archive))):
            with VoiceRecording(user.user_id, session_id) as recording:
                recording.audio("operator", b"\x00\x01")
                recording.audio("assistant", b"\x00\x01")
                recording.text("assistant", "Hi")
            folder = Path(archive, user.user_id, str(session_id))
            self.assertTrue((folder / ".complete").is_file())
            for name, rate in (("operator", 16000), ("assistant", 24000)):
                with wave.open(str(folder / f"{name}.wav"), "rb") as track:
                    self.assertEqual(track.getframerate(), rate)
                    self.assertEqual(track.readframes(1), b"\x00\x01")
            message = json.loads((folder / "transcript.jsonl").read_text(encoding="utf-8"))
            self.assertEqual(message["speaker"], "assistant")
            self.assertEqual(message["text"], "Hi")
            self.assertTrue(message["timestamp"])

    def test_cited_page_with_a_diagram_has_a_png_preview(self):
        import fitz

        with TemporaryDirectory() as archive:
            file = Path(archive, "sample.pdf")
            with fitz.open() as document:
                page = document.new_page()
                page.insert_text((100, 100), "Plain text")
                page = document.new_page()
                page.draw_polyline([(100, 100), (170, 50), (210, 120)], closePath=True)
                document.save(file)
            self.assertIsNone(page_image(file, 1, True))
            self.assertTrue(page_image(file, 2, True).startswith(b"\x89PNG"))
