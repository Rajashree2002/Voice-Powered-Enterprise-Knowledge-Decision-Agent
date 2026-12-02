"""Server-side Gemini Live relay and signed-in shop-floor tools."""
import asyncio
import base64
import binascii
from contextlib import suppress
import json
import logging
import re
import time
import unicodedata
from uuid import uuid4
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState
from websockets.exceptions import ConnectionClosed
from websockets.legacy.client import connect

from api.auth import get_current_user
from api.plant_actions import OrderDetails, draft_order, list_spares, plant_user, submit_order
from api.plant_knowledge import KnowledgeDraft, save_knowledge_draft
from configs.settings import get_settings

router = APIRouter()
logger = logging.getLogger(__name__)
LIVE_URL = ("wss://generativelanguage.googleapis.com/ws/"
            "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
CONFIRMATIONS = {"yes", "confirm", "yes confirm", "aama", "aama confirm",
                 "haan", "haan confirm", "हाँ", "हाँ कन्फर्म", "ஆம்", "ஆமா", "ஆமா கன்ஃபர்ம்"}
SPOKEN_IDENTIFIER = re.compile(r"\b(?:[A-Za-z]{1,12}-(?:[A-Za-z]{1,12}-)?\d{2,16}|(?:INC|REQ)\d{2,16})\b",
                               re.IGNORECASE)


def explicit_confirmation(transcript: str) -> bool:
    normalized = unicodedata.normalize("NFKC", transcript).casefold()
    return " ".join(re.sub(r"[.,!।…]+", " ", normalized).split()) in CONFIRMATIONS


def preserve_identifiers(english_query: str, transcript: str) -> str:
    original = {identifier.casefold(): identifier for identifier in SPOKEN_IDENTIFIER.findall(transcript)}
    english_query = SPOKEN_IDENTIFIER.sub(lambda match: original.get(match[0].casefold(), match[0]),
                                          english_query)
    present = {identifier.casefold() for identifier in SPOKEN_IDENTIFIER.findall(english_query)}
    missing = [identifier for key, identifier in original.items() if key not in present]
    suffix = " ".join(missing[:6])
    if not suffix:
        return english_query[:500]
    return f"{english_query[:499 - len(suffix)].rstrip()} {suffix}"


def function(name, description, properties=None, required=()):
    declaration = {"name": name, "description": description}
    if properties:
        declaration["parameters"] = {
            "type": "OBJECT",
            "properties": {name: {"type": "STRING"} for name in properties},
            "required": list(required),
        }
    return declaration


TOOLS = [
    function("search_knowledge", "Retrieve grounded plant guidance using an English query. "
             "Preserve all identifiers verbatim.", ["query"], ["query"]),
    function("lookup_tickets", "Look up past Plant breakdowns. Keep error and ticket codes verbatim.",
             ["query"], ["query"]),
    function("check_spares", "Check the mock inventory by exact part ID or short description.",
             ["query"], ["query"]),
    function("draft_order", "Draft a mock work order or fault log. Priority is low, medium, or high. "
             "Kind is work_order or fault_log.", ["machine", "fault", "priority", "kind"],
             ["machine", "fault", "priority", "kind"]),
    function("submit_order", "Only call after a new user turn with an explicit spoken yes "
             "to the current draft after your complete read-back."),
    function("draft_knowledge", "Save a technician's fix for review only when the technician asks "
             "to record it. Capture their words without inventing details.", ["machine", "symptom", "steps"],
             ["machine", "symptom", "steps"]),
]
INSTRUCTIONS = (
    "You are a voice copilot for a manufacturing pilot with mock maintenance actions. "
    "Reply in the language and code-switching style of the operator's latest speech, including English, Hindi, "
    "Tamil, Hinglish, and Tanglish, even when evidence or tool output is in English. "
    "Honor an explicit request to switch languages. Identify machine, error code, issue and intent. "
    "Offer a mock work order if the reported plant fix failed. "
    "Never invent a fix, source, stock quantity, or order ID. Mock pilot material is not operating advice. "
    "For a requested action, draft it, read back all fields, and ask for an explicit yes in a separate "
    "turn. Call submit_order only after that yes and speak the returned order ID. If the user asks for "
    "an edit, replace the draft and ask for confirmation again. The console also supports confirming, "
    "editing and cancelling the draft. When a technician explicitly requests saving their own fix, "
    "use draft_knowledge and tell them it is awaiting review."
)

KNOWLEDGE_INSTRUCTIONS = {
    "general": (
        "Knowledge retrieval is disabled. Answer general questions directly from general knowledge. "
        "For site-specific facts or procedures, explain that the operator can enable Manufacturing RAG "
        "and provide only clearly labeled general guidance. Never invent plant procedures or settings."
    ),
    "manufacturing": (
        "Manufacturing RAG is enabled. For a manufacturing knowledge question, translate it into English "
        "for search while preserving exact identifiers and call search_knowledge before answering. "
        "When grounded, use the returned evidence and speak its source numbers. For unrelated questions, "
        "give a general answer directly. If the search has no source, say you found no matching "
        "manufacturing source and give the returned general guidance in the operator's language without "
        "source numbers. Offer a mock work order for unresolved plant faults only."
    ),
}
RETRIEVAL_TOOLS = {"search_knowledge", "lookup_tickets"}


def live_setup(knowledge_mode="general"):
    tools = [tool for tool in TOOLS if knowledge_mode == "manufacturing" or tool["name"] not in RETRIEVAL_TOOLS]
    return {"setup": {
        "model": "models/" + get_settings().gemini_live_model,
        "generationConfig": {"responseModalities": ["AUDIO"]},
        "systemInstruction": {"parts": [{"text": INSTRUCTIONS + " " + KNOWLEDGE_INSTRUCTIONS[knowledge_mode]}]},
        "inputAudioTranscription": {}, "outputAudioTranscription": {},
        "tools": [{"functionDeclarations": tools}],
    }}


def live_connection(key):
    return connect(f"{LIVE_URL}?{urlencode({'key': key})}", open_timeout=12, max_size=2**21)


class VoiceSession:
    def __init__(self, browser, upstream, token, knowledge_mode="general"):
        self.browser = browser
        self.upstream = upstream
        self.token = token
        self.knowledge_mode = knowledge_mode
        self.session_id = str(uuid4())
        self.pending = None
        self.draft_audio_sent = False
        self.read_back = False
        self.steps = 0
        self.transcript = ""
        self.turn_started = None
        self.first_audio = False
        self.tool_pending = False

    async def send(self, message):
        await self.upstream.send(json.dumps(message))

    async def call(self, name, args):
        from api.main import ChatRequest, chat, search_tickets_v2

        if name in RETRIEVAL_TOOLS and self.knowledge_mode != "manufacturing":
            return {"error": "Manufacturing RAG is disabled for this session."}
        user = await plant_user(await get_current_user(self.token))
        if name == "submit_order":
            if not self.read_back or not explicit_confirmation(self.transcript):
                return {"error": "Ask the operator to say a standalone yes after the full read-back."}
            return await self.confirm(user)
        if name == "draft_order":
            details = OrderDetails.model_validate(args)
            self.pending = draft_order(details, user)
            self.draft_audio_sent = False
            self.read_back = False
            await self.browser.send_json({"type": "draft", "draft": self.pending})
            return details.model_dump()
        if name == "draft_knowledge":
            details = KnowledgeDraft.model_validate(args)
            result = await run_in_threadpool(save_knowledge_draft, details, user)
            await self.browser.send_json({"type": "knowledge_saved", **result})
            return result
        query = str(args.get("query", "")).strip()[:500]
        if not query:
            return {"error": "Provide a search query."}
        if name == "search_knowledge":
            query = preserve_identifiers(query, self.transcript)
            # Plant voice cannot fall back to wider repositories even when an
            # administrator starts the session.
            scoped_user = user.model_copy(update={"role": "employee", "access_roles": ["PLANT"]})
            response = await chat(ChatRequest(query=query, session_id=self.session_id,
                                              knowledge_mode="manufacturing", provider="gemini"),
                                  current_user=scoped_user)
            evidence = response.model_dump(include={"answer", "citations", "confidence_label",
                                                     "low_confidence", "pipeline_trace", "latency_ms",
                                                     "answer_mode", "general_fallback"})
            await self.browser.send_json({"type": "evidence", **evidence})
            if response.low_confidence or not response.citations:
                return {"grounded": False, "general_answer": response.answer}
            return {"answer": response.answer, "confidence": response.confidence_label,
                    "sources": [{"number": index, "source": citation.get("source"),
                                 "page": citation.get("page")} for index, citation in
                                enumerate(response.citations, start=1)]}
        if name == "lookup_tickets":
            result = await search_tickets_v2(query, "Plant", None, 3, current_user=user)
            return {"tickets": [{key: row.get(key) for key in ("ticket_id", "subject", "resolution")}
                                for row in result.get("tickets", [])]}
        if name == "check_spares":
            return {"spares": await run_in_threadpool(list_spares, query[:120], user)}
        return {"error": "Unknown tool."}

    async def confirm(self, user):
        if not self.pending or not self.read_back:
            return {"error": "There is no pending work-order draft."}
        token = self.pending["draft_token"]
        result = await run_in_threadpool(submit_order, token, user)
        if self.pending and self.pending["draft_token"] == token:
            self.pending = None
            self.read_back = False
        await self.browser.send_json({"type": "submitted", **result})
        return result

    async def browser_to_google(self):
        while True:
            raw = await self.browser.receive_text()
            if len(raw) > 90000:
                await self.browser.close(code=1009)
                return
            message = json.loads(raw)
            if not isinstance(message, dict):
                continue
            kind = message.get("type")
            if kind == "audio" and not self.tool_pending:
                data = message.get("data")
                if not isinstance(data, str):
                    continue
                try:
                    if len(base64.b64decode(data, validate=True)) % 2:
                        continue
                except (ValueError, binascii.Error):
                    continue
                await self.send({"realtimeInput": {"audio": {"data": data, "mimeType": "audio/pcm;rate=16000"}}})
            elif kind == "audio_end" and not self.tool_pending:
                await self.send({"realtimeInput": {"audioStreamEnd": True}})
            elif kind in {"confirm", "cancel", "edit"} and not self.tool_pending:
                if not self.pending or message.get("draft_token") != self.pending["draft_token"]:
                    continue
                user = await plant_user(await get_current_user(self.token))
                if kind == "confirm":
                    if not self.read_back:
                        continue
                    result = await self.confirm(user)
                    notice = f"The operator confirmed from the console. The saved order ID is {result['order_id']}."
                elif kind == "cancel":
                    self.pending = None
                    self.read_back = False
                    notice = "The operator cancelled the draft from the console."
                    await self.browser.send_json({"type": "draft", "draft": None})
                else:
                    try:
                        details = OrderDetails.model_validate(message.get("details"))
                    except ValueError:
                        await self.browser.send_json({"type": "error", "message": "Review the draft fields and try again."})
                        continue
                    self.pending = draft_order(details, user)
                    self.draft_audio_sent = False
                    self.read_back = False
                    await self.browser.send_json({"type": "draft", "draft": self.pending})
                    notice = "The operator edited the draft. Read it back and ask for confirmation: " + json.dumps(details.model_dump())
                await self.send({"realtimeInput": {"text": notice}})

    async def google_to_browser(self):
        async for raw in self.upstream:
            message = json.loads(raw)
            content = message.get("serverContent", {})
            if message.get("voiceActivity", {}).get("type") == "ACTIVITY_START":
                self.turn_started = time.monotonic()
                self.first_audio = False
            if content.get("interrupted"):
                await self.browser.send_json({"type": "interrupted"})
                if not self.read_back:
                    self.draft_audio_sent = False
                self.transcript = ""
                self.steps = 0
                if self.first_audio:
                    self.turn_started = None
                self.first_audio = False
            for key, speaker in (("inputTranscription", "operator"), ("outputTranscription", "assistant")):
                transcript = content.get(key, {}).get("text", "")
                if transcript:
                    if speaker == "operator":
                        self.transcript = (self.transcript + transcript)[-600:]
                        if self.turn_started is None:
                            self.turn_started = time.monotonic()
                    await self.browser.send_json({"type": "transcript", "speaker": speaker, "text": transcript})
            for part in content.get("modelTurn", {}).get("parts", []):
                audio = part.get("inlineData", {})
                if audio.get("mimeType", "").startswith("audio/pcm") and audio.get("data"):
                    if self.pending:
                        self.draft_audio_sent = True
                    latency = None
                    if not self.first_audio and self.turn_started is not None:
                        latency = round((time.monotonic() - self.turn_started) * 1000)
                        self.first_audio = True
                    await self.browser.send_json({"type": "audio", "data": audio["data"], "latency_ms": latency})
            calls = message.get("toolCall", {}).get("functionCalls", [])
            if calls:
                self.tool_pending = True
                try:
                    responses = []
                    for call in calls:
                        self.steps += 1
                        try:
                            result = (await self.call(call["name"], call.get("args", {})) if self.steps <= 4
                                      else {"error": "Tool limit reached for this turn."})
                        except Exception as error:
                            logger.warning("Voice tool failed: %s (%s)", call["name"], type(error).__name__)
                            result = {"error": "The plant tool could not complete this request."}
                        responses.append({"id": call["id"], "name": call["name"], "response": result})
                    await self.send({"toolResponse": {"functionResponses": responses}})
                finally:
                    self.tool_pending = False
            if content.get("turnComplete"):
                elapsed = (round((time.monotonic() - self.turn_started) * 1000)
                           if self.turn_started is not None and self.first_audio else None)
                await self.browser.send_json({"type": "turn_complete", "latency_ms": elapsed})
                if self.pending and not self.read_back and self.draft_audio_sent and not content.get("interrupted"):
                    self.read_back = True
                    await self.browser.send_json({"type": "draft_ready"})
                self.steps = 0
                self.transcript = ""
                if self.first_audio:
                    self.turn_started = None
                self.first_audio = False
            if message.get("usageMetadata"):
                await self.browser.send_json({"type": "usage", "usage": message["usageMetadata"]})

    async def run(self):
        await self.send(live_setup(self.knowledge_mode))
        setup = json.loads(await asyncio.wait_for(self.upstream.recv(), timeout=20))
        if "setupComplete" not in setup:
            raise ValueError("Gemini Live setup was not acknowledged.")
        await self.browser.send_json({"type": "ready"})
        tasks = [asyncio.create_task(self.browser_to_google()), asyncio.create_task(self.google_to_browser())]
        try:
            done, _ = await asyncio.wait(tasks, timeout=600, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


@router.websocket("/voice/live")
async def voice_live(websocket: WebSocket):
    await websocket.accept()
    try:
        auth = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        token = auth.get("token") if isinstance(auth, dict) else None
        if not isinstance(token, str) or not token or len(token) > 8192:
            raise HTTPException(401, "Sign in first.")
        knowledge_mode = auth.get("knowledge_mode", "general")
        if not isinstance(knowledge_mode, str) or knowledge_mode not in KNOWLEDGE_INSTRUCTIONS:
            raise HTTPException(422, "Choose a supported knowledge mode.")
        await plant_user(await get_current_user(token))
        key = get_settings().gemini_api_key.get_secret_value()
        if not key:
            await websocket.send_json({"type": "error", "message": "Gemini is not configured on this server."})
            return
        async with live_connection(key) as upstream:
            await VoiceSession(websocket, upstream, token, knowledge_mode).run()
    except WebSocketDisconnect:
        return
    except HTTPException as error:
        await websocket.send_json({"type": "error", "message": error.detail})
    except ConnectionClosed as error:
        logger.info("Gemini Live closed the session with code %s", error.code)
        message = ("Gemini Live credits are depleted for this API project."
                   if "credits are depleted" in error.reason.lower()
                   else "Gemini Live ended the session. Reconnect to try again.")
        await websocket.send_json({"type": "error", "message": message})
    except (OSError, ValueError, TypeError, TimeoutError) as error:
        logger.info("Voice session ended: %s", type(error).__name__)
        await websocket.send_json({"type": "error", "message": "The voice session ended. Reconnect to try again."})
    except Exception as error:
        logger.warning("Voice session failed: %s", type(error).__name__)
        await websocket.send_json({"type": "error", "message": "Could not connect to Gemini Live."})
    finally:
        if websocket.application_state is WebSocketState.CONNECTED and websocket.client_state is WebSocketState.CONNECTED:
            with suppress(OSError, RuntimeError):
                await websocket.close()
