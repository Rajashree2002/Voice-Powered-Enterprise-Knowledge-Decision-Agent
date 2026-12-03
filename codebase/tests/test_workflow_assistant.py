import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from api.voice import VoiceSession, spoken_language
from api.workflow_assistant import identify_workflow


class WorkflowAssistantTests(unittest.IsolatedAsyncioTestCase):
    async def test_workflow_routes_the_latest_language_and_does_not_send_prior_answers(self):
        llm = SimpleNamespace(complete_prompt=AsyncMock(return_value=json.dumps({
            "action": "inbox", "reply": "Voici vos notifications.",
            "filters": {"kind": "schedule", "start_date": "2026-12-02", "end_date": "2026-12-08"},
        })))
        result = await identify_workflow(llm, "Montre mes notifications de maintenance", history=[
            {"role": "user", "content": "How does maintenance work?"},
            {"role": "assistant", "content": "Private retrieved excerpt"},
        ])
        self.assertEqual(result.action, "inbox")
        self.assertEqual(result.filters.kind, "schedule")
        self.assertEqual(result.reply, "Voici vos notifications.")
        prompt = json.loads(llm.complete_prompt.await_args.args[3])
        self.assertEqual(prompt["latest_message"], "Montre mes notifications de maintenance")
        self.assertEqual(prompt["prior_turns"], ["How does maintenance work?"])

    async def test_invalid_model_range_falls_through_without_querying_an_inbox(self):
        llm = SimpleNamespace(complete_prompt=AsyncMock(return_value=json.dumps({
            "action": "inbox", "reply": "Here are your notifications",
            "filters": {"start_date": "2026-12-02"},
        })))
        self.assertIsNone(await identify_workflow(llm, "Show my notifications"))

    async def test_voice_ticket_needs_matching_tool_and_separate_confirmation(self):
        session = VoiceSession(SimpleNamespace(send_json=AsyncMock()), None, "token")
        session.confirm = AsyncMock(return_value={"ticket_id": "REQ-TEST"})
        with (patch("api.voice.get_current_user", new_callable=AsyncMock),
              patch("api.voice.plant_user", new_callable=AsyncMock)):
            await session.call("draft_ticket", {"subject": "Belt jam", "description": "Belt stuck", "priority": "high"})
            session.transcript = "yes"
            self.assertIn("error", await session.call("submit_ticket", {}))
            session.read_back = True
            self.assertIn("error", await session.call("submit_ticket", {}))
            session.mic_turn += 1
            self.assertIn("error", await session.call("submit_order", {}))
            session.transcript = "yes, check the status"
            self.assertIn("error", await session.call("submit_ticket", {}))
            session.transcript = "yes"
            self.assertEqual(await session.call("submit_ticket", {}), {"ticket_id": "REQ-TEST"})
            session.confirm.assert_awaited_once()

    def test_speech_language_accepts_locales_outside_the_original_pilot(self):
        self.assertEqual(spoken_language("ta"), "Tamil")
        self.assertEqual(spoken_language("mr-IN"), "mr-IN")
        self.assertEqual(spoken_language("fr-CA"), "fr-CA")
        self.assertEqual(spoken_language(""), "")

    async def test_voice_tools_get_current_language_on_successive_turns(self):
        async def upstream():
            for message, language in (("Show my schedule", "en"), ("Muéstrame mis avisos", "es-MX")):
                yield json.dumps({"serverContent": {"inputTranscription": {"text": message, "languageCode": language}}})
                yield json.dumps({"toolCall": {"functionCalls": [{"id": language, "name": "personal_notifications"}]}})
                yield json.dumps({"serverContent": {"turnComplete": True}})

        browser = SimpleNamespace(send_json=AsyncMock())
        session = VoiceSession(browser, upstream(), "token")
        session.send = AsyncMock()

        async def tool_reply(name, args):
            return {"reply_language": session.speech_language}

        session.call = tool_reply
        await session.google_to_browser()
        languages = [call.args[0]["toolResponse"]["functionResponses"][0]["response"]["reply_language"]
                     for call in session.send.await_args_list]
        self.assertEqual(languages, ["English", "es-MX"])
