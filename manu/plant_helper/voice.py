"""Voice engines. The server decides WHAT is said; an engine only hears and voices.

Gemini Live is used as ears and mouth, not as the brain: transcripts come out of it, and our own
text (step wording, read-backs) goes in with an instruction to say it. A safety step is therefore
never paraphrased by the model. `verbatim=True` beats are spoken word for word; other beats may be
localised into the worker's language with codes and numbers kept exactly.
"""
import asyncio, os, re
from dataclasses import dataclass

# ---------------- speech-shaped generation: prompt + output contract ----------------
SYSTEM_PROMPT = """You are the friendly voice of a shop-floor helper, talking with a worker at a machine.
Each turn you are given a line to speak. Say it naturally, like a calm, warm colleague, in short sentences.
- If the line starts with VERBATIM, say it word for word in English. Safety steps are never reworded.
- Otherwise say it in the language the worker is using (Tamil, Hindi, English, or a mix). Keep every code,
  part number, machine ID, unit and number exactly as written.
- Speak plain words only: no markdown, lists or reading out brackets.
- Do not make up facts or answer technical questions on your own; the line you are given is the answer.
- If you cannot hear the worker clearly, just ask them to say it again."""

CONTRACT = dict(max_words=45, max_sentences=3)

def contract_violations(text: str, one_step=False):
    """Check any text bound for the speaker. Used on every generated utterance before it is voiced."""
    v = []
    if re.search(r"[*_`#>]|^\s*[-•]\s", text, re.M): v.append("markdown or bullet characters")
    if re.search(r"\[[^\]]*\]", text): v.append("bracketed citation or marker")
    if re.search(r"\b(?:MAN|SOP|POL|EHS)-[A-Z]{3}-\d{3}\b", text): v.append("document ID in speech (citations go on screen)")
    if re.search(r"§|\bSection \d", text): v.append("section reference")
    n = len(text.split())
    if n > CONTRACT["max_words"] and one_step: v.append(f"{n} words for one step (max {CONTRACT['max_words']})")
    if one_step and len(re.findall(r"\b(?:Step|step) \d+\b", text)) > 1: v.append("more than one step in one utterance")
    return v

# ---------------- engine interface ----------------
@dataclass
class Transcript:
    text: str
    final: bool

class SpeechEngine:
    async def start(self): ...
    async def feed(self, pcm16_16k: bytes): ...
    def transcripts(self):                      # async iterator of Transcript
        async def _e():
            return
            yield
        return _e()
    async def say(self, text: str, verbatim: bool, on_audio): ...
    async def cancel(self): ...
    async def close(self): ...

class NullSpeech(SpeechEngine):
    """No server-side voice: the browser speaks and listens (Web Speech API), or a text transcript is typed."""
    kind = "browser"

class GeminiDirect(NullSpeech):
    """The browser talks to Gemini Live itself (short-lived token from POST /voice/token). The server holds no audio:
    it still receives the worker's final transcript as text, decides every reply, and sends it back as a caption
    that the browser has Gemini read out. Safety gates, lockout and audit stay here."""
    kind = "gemini-direct"

class GeminiLive(SpeechEngine):
    kind = "gemini"
    def __init__(self, client=None, model=None, voice=None):
        from google import genai
        self._types = __import__("google.genai.types", fromlist=["types"])
        self.client = client or genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=self._types.HttpOptions(api_version="v1beta"))  # Live is v1beta-only; newer SDKs default to v1 (404)
        self.model = model or os.environ.get("PLANT_LIVE_MODEL", "gemini-2.5-flash-native-audio-preview-09-2025")
        self.voice = voice or os.environ.get("PLANT_LIVE_VOICE", "Kore")
        self.q: asyncio.Queue = asyncio.Queue()
        self._cm = self.s = self._rx = None
        self._on_audio = None; self._turn_done = asyncio.Event(); self._speaking = False
        self._auto_active = False; self._expect_interrupt = False; self._buf = ""; self._final_h = None

    def config(self):
        t = self._types
        return t.LiveConnectConfig(
            response_modalities=["AUDIO"], system_instruction=SYSTEM_PROMPT,
            input_audio_transcription=t.AudioTranscriptionConfig(),
            output_audio_transcription=t.AudioTranscriptionConfig(),
            speech_config=t.SpeechConfig(voice_config=t.VoiceConfig(prebuilt_voice_config=t.PrebuiltVoiceConfig(voice_name=self.voice))),
            realtime_input_config=t.RealtimeInputConfig(automatic_activity_detection=t.AutomaticActivityDetection(silence_duration_ms=500)))

    async def start(self):
        self._cm = self.client.aio.live.connect(model=self.model, config=self.config())
        self.s = await self._cm.__aenter__()
        self._rx = asyncio.create_task(self._receive())

    def _final_now(self):
        text, self._buf = self._buf.strip(), ""
        if text: self.q.put_nowait(Transcript(text, True))

    def _debounce_final(self):
        """Gemini only starts its own reply ~2.5 s after the worker stops. The words stop arriving much sooner,
        so a short quiet gap in the transcript is the end of the utterance."""
        if self._final_h: self._final_h.cancel()
        self._final_h = asyncio.get_running_loop().call_later(0.6, self._final_now)

    async def _receive(self):
        """Gemini answers every utterance on its own. We never want that answer: its audio is dropped and only
        audio produced by say() is forwarded."""
        try:
            async for m in self.s.receive():
                sc = getattr(m, "server_content", None)
                if not sc: continue
                it = getattr(sc, "input_transcription", None)
                if it and it.text:
                    self._buf += it.text; await self.q.put(Transcript(self._buf.strip(), False)); self._debounce_final()
                model_out = bool(getattr(sc, "model_turn", None)) or bool(getattr(getattr(sc, "output_transcription", None), "text", None))
                if model_out and not self._speaking:
                    self._auto_active = True                       # the model's own reply: never voiced
                    if self._final_h: self._final_h.cancel()
                    self._final_now()                               # backstop if the debounce has not fired yet
                if getattr(sc, "model_turn", None) and self._speaking and not self._expect_interrupt:
                    for p in sc.model_turn.parts or []:
                        if getattr(p, "inline_data", None) and p.inline_data.data and self._on_audio: await self._on_audio(p.inline_data.data)
                if getattr(sc, "interrupted", False):
                    if self._expect_interrupt: self._expect_interrupt = False      # our say() cut off the model's own reply
                    else: self._turn_done.set()                                     # the worker spoke over us: a real barge-in
                    self._auto_active = False
                if getattr(sc, "turn_complete", False):
                    if self._speaking and self._expect_interrupt: self._expect_interrupt = False   # the model's own reply ended; ours follows
                    elif self._speaking: self._turn_done.set()
                    else: self._auto_active = False
        except asyncio.CancelledError: raise
        except Exception: await self.q.put(Transcript("", True))        # surfaces as 'no transcript'; gateway stays up

    async def feed(self, pcm):
        if self.s: await self.s.send_realtime_input(audio=self._types.Blob(data=pcm, mime_type="audio/pcm;rate=16000"))

    def transcripts(self):
        async def gen():
            while True:
                t = await self.q.get()
                if t is None: return
                yield t
        return gen()

    async def say(self, text, verbatim, on_audio):
        if not self.s: return
        v = contract_violations(text)
        if v: raise ValueError("utterance breaks the speech contract: " + "; ".join(v))
        self._on_audio, self._speaking = on_audio, True; self._turn_done.clear()
        self._expect_interrupt = self._auto_active
        mode = "VERBATIM, in English, exactly:" if verbatim else "Say, in the worker's language:"
        await self.s.send_client_content(turns=self._types.Content(role="user", parts=[self._types.Part(text=f"{mode} {text}")]), turn_complete=True)
        try: await asyncio.wait_for(self._turn_done.wait(), 60)
        finally: self._speaking = False

    async def cancel(self):
        self._turn_done.set()          # drop remaining audio locally; Gemini's own VAD interrupts server-side when the worker speaks

    async def close(self):
        if self._rx: self._rx.cancel()
        if self._cm:
            try: await self._cm.__aexit__(None, None, None)
            except Exception: pass
        await self.q.put(None); self.s = None

def default_engine_factory():
    """GeminiLive when a key is configured, otherwise the browser does the speaking."""
    if os.environ.get("GEMINI_API_KEY"):
        # PLANT_VOICE_MODE=server keeps the old path (audio relayed through this server); the default is direct
        return GeminiLive if os.environ.get("PLANT_VOICE_MODE", "direct").lower() == "server" else GeminiDirect
    return NullSpeech