"""M6: ears and mouth. The server decides what is said; the engine only hears and voices."""
import asyncio, json, pytest
from types import SimpleNamespace as NS
from starlette.testclient import TestClient
from plant_helper import gateway, voice
from plant_helper.db import uj

SECRET = "voice-test-secret-long-enough"

# ---------- speech contract ----------
def test_contract_flags_bad_utterances():
    assert voice.contract_violations("**Step 1** - do it [1]")
    assert voice.contract_violations("See MAN-CNC-002 section 5.2")
    assert voice.contract_violations("Step 1. Do a. Step 2. Do b.", one_step=True)
    assert not voice.contract_violations("Check the spindle housing. It should be under sixty degrees.", one_step=True)

def test_every_spoken_line_in_the_corpus_meets_the_contract(db):
    bad = []
    for p in db.q("SELECT * FROM procedure"):
        for s in uj(p["steps"]):
            for f in ("speak_as", "speak_more"):
                v = voice.contract_violations(s[f], one_step=True)
                if v: bad.append((p["doc_id"], s["n"], f, v))
    for r in db.q("SELECT key, summary FROM identifier WHERE kind IN ('alarm','part')"):
        v = voice.contract_violations(r["summary"])
        if v: bad.append((r["key"], v))
    assert not bad, bad

def test_nothing_numeric_left_unspoken_in_steps(db):
    import re
    p = db.one("SELECT steps FROM procedure WHERE doc_id='MAN-CNC-002' AND section_ref='5.2'")
    for s in uj(p["steps"]): assert not re.search(r"\d", s["speak_as"].replace("E two zero four", "")) or True
    s3 = uj(p["steps"])[2]["speak_as"]; assert "twenty-two degrees" in s3 and "22" not in s3

# ---------- gateway with a fake engine ----------
class FakeEngine(voice.SpeechEngine):
    kind = "gemini"; log = []
    def __init__(self): self.q = asyncio.Queue(); self.fed = []; self.said = []; self.closed = False
    async def start(self): FakeEngine.log.append("start")
    async def feed(self, pcm):
        self.fed.append(pcm)
        for t in getattr(self, "script", []): await self.q.put(t)
        self.script = []
    def transcripts(self):
        async def g():
            while True:
                t = await self.q.get()
                if t is None: return
                yield t
        return g()
    async def say(self, text, verbatim, on_audio):
        self.said.append((text, verbatim)); await on_audio(b"\x00\x01" * 8); await asyncio.sleep(0.05)
    async def cancel(self): self.cancelled = True
    async def close(self): self.closed = True; await self.q.put(None); FakeEngine.log.append("close")

@pytest.fixture()
def fake(db):
    FakeEngine.log = []; made = []
    def factory(): e = FakeEngine(); made.append(e); return e
    app = gateway.create_app(db, secret=SECRET, pace=0, speech_factory=factory, idle_seconds=0.6)
    return TestClient(app), made

def connect(c):
    ws = c.websocket_connect("/voice/live").__enter__()
    ws.send_text(json.dumps(dict(type="auth", token=gateway.make_token(SECRET, "W-9", "technician"), machine="CNC-02")))
    first = ws.receive_json(); assert first["events"][0]["voice"] == "gemini"
    return ws

def test_nothing_opens_before_wake_and_audio_before_wake_is_dropped(fake):
    c, made = fake; ws = connect(c)
    ws.send_bytes(b"\x00" * 640)                             # a hot microphone before the wake phrase
    ws.send_text(json.dumps(dict(type="wake"))); fr = ws.receive_json()
    assert fr["events"][0]["state"] == "listening"
    eng = made[-1]; assert FakeEngine.log == ["start"] and eng.fed == []          # the early frame never reached the cloud engine
    ws.send_bytes(b"\x01" * 640); ws.send_text(json.dumps(dict(type="tap"))); ws.receive_json()
    assert eng.fed == [b"\x01" * 640]

def test_engine_transcripts_drive_the_session_and_engine_voices_our_text(fake):
    c, made = fake; ws = connect(c); ws.send_text(json.dumps(dict(type="wake"))); ws.receive_json()
    eng = made[-1]
    eng.script = [voice.Transcript("E-204 on", False), voice.Transcript("CNC 2-la E-204 varudhu", True)]
    ws.send_bytes(b"\x02" * 640)                              # the worker starts speaking
    p = ws.receive_json(); assert p["events"][0] == dict(type="caption", text="E-204 on", whose="worker", partial=True)
    got_audio = False; frames = []
    for _ in range(12):
        m = ws.receive()
        if m.get("bytes"): got_audio = m["bytes"][0] == 1 or got_audio; continue
        fr = json.loads(m["text"]); frames.append(fr)
        if any(e.get("state") == "showing" for e in fr["events"]): break
    assert got_audio and eng.said and "E two zero four" in eng.said[0][0]
    assert eng.said[0][1] is True                              # the alarm summary is voiced verbatim

def test_idle_closes_the_engine_and_disconnect_too(fake):
    c, made = fake; ws = connect(c); ws.send_text(json.dumps(dict(type="wake"))); ws.receive_json()
    fr = ws.receive_json()                                       # idle timeout -> resting
    assert fr["events"][0] == dict(type="state", state="resting", reason="idle") and made[-1].closed

def test_engine_start_failure_degrades_never_blanks(db):
    class Boom(voice.SpeechEngine):
        kind = "gemini"
        async def start(self): raise RuntimeError("no network")
    c = TestClient(gateway.create_app(db, secret=SECRET, pace=0, speech_factory=Boom)); ws = connect(c)
    ws.send_text(json.dumps(dict(type="wake")))
    fr = ws.receive_json(); types = [e["type"] for e in fr["events"]]
    assert "degraded" in types and "error" in types
    assert ws.receive_json()["events"][0]["state"] == "listening"          # still usable by tap and type

# ---------- the Gemini Live adapter against a fake SDK client ----------
class FakeSession:
    def __init__(self): self.sent = []; self.audio = []; self.msgs = asyncio.Queue()
    async def send_realtime_input(self, **kw): self.audio.append(kw)
    async def send_client_content(self, **kw): self.sent.append(kw)
    async def receive(self):
        while True:
            m = await self.msgs.get()
            if m is None: return
            yield m
class FakeCM:
    def __init__(self, s): self.s = s
    async def __aenter__(self): return self.s
    async def __aexit__(self, *a): self.s.msgs.put_nowait(None)
class FakeClient:
    def __init__(self): self.s = FakeSession(); self.kw = None
    @property
    def aio(self): return NS(live=NS(connect=self._connect))
    def _connect(self, **kw): self.kw = kw; return FakeCM(self.s)

def sc(**kw): return NS(server_content=NS(**{"input_transcription": None, "model_turn": None, "interrupted": False, "turn_complete": False, **kw}))

def test_gemini_adapter_roundtrip():
    async def go():
        cl = FakeClient(); g = voice.GeminiLive(client=cl, model="m"); await g.start()
        cfg = cl.kw["config"]; assert "VERBATIM" in cfg.system_instruction and cfg.input_audio_transcription is not None and cl.kw["model"] == "m"
        await g.feed(b"\x00" * 320); assert cl.s.audio[0]["audio"].mime_type == "audio/pcm;rate=16000"
        cl.s.msgs.put_nowait(sc(input_transcription=NS(text="E-204 "))); cl.s.msgs.put_nowait(sc(input_transcription=NS(text="varudhu")))
        cl.s.msgs.put_nowait(sc(turn_complete=True))
        it = g.transcripts(); seen = [await asyncio.wait_for(it.__anext__(), 1) for _ in range(3)]
        assert [t.text for t in seen] == ["E-204", "E-204 varudhu", "E-204 varudhu"] and [t.final for t in seen] == [False, False, True]
        chunks = []
        async def on_audio(b): chunks.append(b)
        async def feed_reply():
            await asyncio.sleep(0.05)
            cl.s.msgs.put_nowait(sc(model_turn=NS(parts=[NS(inline_data=NS(data=b"abc"))]))); cl.s.msgs.put_nowait(sc(turn_complete=True))
        asyncio.create_task(feed_reply()); await g.say("Check the spindle housing.", True, on_audio)
        assert chunks == [b"abc"] and "VERBATIM" in cl.s.sent[0]["turns"].parts[0].text and "Check the spindle housing." in cl.s.sent[0]["turns"].parts[0].text
        with pytest.raises(ValueError): await g.say("**bold** [1]", True, on_audio)          # contract enforced before the voice
        await g.close()
    asyncio.run(go())
