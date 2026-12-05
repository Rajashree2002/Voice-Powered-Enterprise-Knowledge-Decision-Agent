"""WebSocket gateway. The only component that knows what state the conversation is in.

Contract (see build spec): server -> client frames are {"seq": n, "events": [ {type, ...}, ... ]}.
Every event in one frame applies atomically, so `state` and `caption` that change together are
never split. The client never changes state on its own; if the socket is quiet the orb keeps breathing.
"""
import asyncio, base64, hashlib, hmac, json, os, time
from pathlib import Path
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Request
from fastapi.responses import FileResponse, Response, JSONResponse
from .db import DB, uj
from .session import Session
from . import speech
from .gateway_auth import make_token, check_token
from .voice import NullSpeech, SpeechEngine, default_engine_factory, contract_violations

def create_app(db: DB, secret: str | None = None, pace: float | None = None, speech_factory=None, idle_seconds: float = 25.0,
               retriever=None, allowed_origins=(), data_dir=None):
    secret = secret or os.environ.get("PLANT_SECRET")
    if not secret or secret in ("changeme", "secret", "dev"):
        raise RuntimeError("PLANT_SECRET must be set to a real value. There is no default.")
    pace = float(os.environ.get("PLANT_PACE", "1.0")) if pace is None else pace
    speech_factory = speech_factory or default_engine_factory()
    app = FastAPI(title="Plant Helper")
    if allowed_origins:                             # explicit allow-list; never '*'
        from fastapi.middleware.cors import CORSMiddleware
        app.add_middleware(CORSMiddleware, allow_origins=list(allowed_origins), allow_methods=["GET", "POST"], allow_headers=["authorization", "content-type"])

    def authed(req_headers):
        h = req_headers.get("authorization", "")
        return check_token(secret, h.removeprefix("Bearer ").strip()) if h else None

    @app.get("/health")
    def health(): return {"ok": True}

    @app.post("/voice/token")
    def voice_token(request: Request):
        """Hands a signed-in worker a one-session, one-minute-to-start Gemini Live token. The real API key never leaves the server."""
        who = authed(request.headers)
        if not who: raise HTTPException(401, "sign in first")
        if who[1] not in ("operator", "technician"): raise HTTPException(403, "worker token required")
        key = os.environ.get("GEMINI_API_KEY")
        if not key: raise HTTPException(503, "GEMINI_API_KEY is not set on the server")
        import datetime
        from google import genai
        from .voice import SYSTEM_PROMPT
        api = os.environ.get("PLANT_TOKEN_API", "v1beta")
        model = os.environ.get("PLANT_LIVE_MODEL", "gemini-2.5-flash-native-audio-preview-12-2025")
        now = datetime.datetime.now(tz=datetime.timezone.utc)
        try:
            client = genai.Client(api_key=key, http_options={"api_version": api})
            tok = client.auth_tokens.create(config={
                "uses": 1, "expire_time": now + datetime.timedelta(minutes=30), "new_session_expire_time": now + datetime.timedelta(minutes=1),
                "live_connect_constraints": {"model": model, "config": {"response_modalities": ["AUDIO"]}}})
        except Exception as ex:
            raise HTTPException(502, "could not create a voice token: " + repr(ex)[:300])
        return {"token": tok.name, "model": model, "voice": os.environ.get("PLANT_LIVE_VOICE", "Kore"), "api": api, "system": SYSTEM_PROMPT}

    @app.get("/figures/{fid}")
    def figure(fid: str):
        f = db.one("SELECT * FROM figure WHERE id=?", fid)
        if not f: raise HTTPException(404)
        if f["asset_svg"]: return Response(f["asset_svg"], media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=31536000, immutable"})
        if f["asset_png"] and Path(f["asset_png"]).exists():
            return FileResponse(f["asset_png"], headers={"Cache-Control": "public, max-age=31536000, immutable"})
        if f["content"]: return JSONResponse(dict(kind="text", rows=uj(f["content"]), caption=f["caption"]))
        raise HTTPException(404)

    from .offline_api import make_offline
    app.include_router(make_offline(db, secret))
    data = Path(data_dir or os.environ.get("PLANT_DATA", "plant_data"))
    from .console import make_console
    app.include_router(make_console(db, secret, data / "uploads", data / "figures"))
    cons = Path(__file__).parent / "console_ui"
    if cons.exists():
        from fastapi.staticfiles import StaticFiles
        app.mount("/console", StaticFiles(directory=str(cons), html=True), name="console")
    client_dir = Path(__file__).parent / "client"
    if client_dir.exists():
        from fastapi.staticfiles import StaticFiles
        app.mount("/app", StaticFiles(directory=str(client_dir), html=True), name="client")

    @app.websocket("/voice/live")
    async def live(ws: WebSocket):
        await ws.accept()
        # first-message token auth: never in the query string
        try:
            first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
        except Exception:
            await ws.close(4400); return
        who = check_token(secret, first.get("token", "")) if first.get("type") == "auth" else None
        if not who:
            await ws.close(4401); return
        worker, role = who
        if role not in ("operator", "technician"):          # console tokens are not worker tokens
            await ws.close(4403); return
        sess = Session(db, worker=worker, role=first.get("role") or role, machine=first.get("machine"), retriever=retriever)
        eng = None; pump = None
        seq = 0
        cancel = asyncio.Event()
        inbox: asyncio.Queue = asyncio.Queue()
        audio_q: asyncio.Queue = asyncio.Queue(maxsize=200)     # mic frames; fed by its own task, not the turn loop
        last_activity = time.monotonic()
        restart_at = 0.0

        async def send(events):
            nonlocal seq
            seq += 1
            await ws.send_text(json.dumps(dict(seq=seq, events=[dict(type=n, **(p if isinstance(p, dict) else dict(value=p))) if p is not None else dict(type=n, value=None) for n, p in events]),
                                          ensure_ascii=False))

        def stages(events):
            """Split a turn into frames at each `state` event; caption stays in the frame with its state."""
            out, cur, seen = [], [], False
            for n, p in events:
                if n == "state" and seen: out.append(cur); cur = []
                if n == "state": seen = True
                cur.append((n, p))
            if cur: out.append(cur)
            return out

        def hold(frame):
            st = next((p["state"] for n, p in frame if n == "state"), None)
            words = max((len(p["text"].split()) for n, p in frame if n == "caption" and p["whose"] == "agent"), default=0)
            return pace * {"thinking": 0.5, "speaking": 0.4 + words / 2.6}.get(st, 0.0)

        async def on_audio(chunk: bytes):
            await ws.send_bytes(b"\x01" + chunk)           # 0x01 = agent audio, PCM16 24 kHz

        async def play(out):
            cancel.clear()
            for fr in stages(out.events):
                if cancel.is_set(): break
                await send(fr)
                spoken = next((p for n, p in fr if n == "caption" and p["whose"] == "agent" and not p.get("partial")), None)
                is_speaking = any(n == "state" and p["state"] == "speaking" for n, p in fr)
                if is_speaking and spoken and eng is not None and getattr(eng, "kind", "") == "gemini":
                    # the engine voices OUR text; the frame's hold is the audio itself, interruptible by barge-in
                    t = asyncio.create_task(eng.say(spoken["text"], spoken.get("verbatim", True), on_audio)); c = asyncio.create_task(cancel.wait())
                    done, _ = await asyncio.wait({t, c}, return_when=asyncio.FIRST_COMPLETED)
                    if c in done: await eng.cancel()
                    for x in (t, c):
                        if not x.done(): x.cancel()
                    if t.done() and not t.cancelled() and t.exception():
                        sess.gate.audit(sess.sid, worker, "voice_error", repr(t.exception()))
                        await send([("error", dict(code="voice", speakable="I can show that on screen instead."))])
                    continue
                h = hold(fr)
                if h:
                    try: await asyncio.wait_for(cancel.wait(), h)
                    except asyncio.TimeoutError: pass

        play_task = None
        async def play_guard(out):
            try: await play(out)
            except asyncio.CancelledError: raise
            except Exception as e:                    # never go blank, never guess
                sess.gate.audit(sess.sid, worker, "error", repr(e))
                await send([("state", dict(state="listening", reason="error")),
                            ("error", dict(code="internal", speakable="Sorry, I lost my place. Please say that again."))])

        async def start_play(out):
            """Speak a reply in the background so the loop keeps reading the worker's words, taps and barge-ins while it talks.
            A new reply replaces one still being spoken (the old one is cut off, never queued behind)."""
            nonlocal play_task
            if play_task is not None and not play_task.done():
                cancel.set()
                try: await play_task
                except (asyncio.CancelledError, Exception): pass
            play_task = asyncio.create_task(play_guard(out))

        async def start_engine():
            """Only on a wake does anything open towards the cloud model."""
            nonlocal eng, pump
            if eng is not None: return
            try:
                e = speech_factory(); await e.start()
            except Exception as ex:
                sess.gate.audit(sess.sid, worker, "voice_error", repr(ex))
                await send([("degraded", dict(mode="voice_unavailable", detail="Speech is unavailable; use the screen.")),
                            ("error", dict(code="voice", speakable="I cannot hear you right now. You can tap and type."))])
                return
            eng = e
            async def pump_t():
                async for t in e.transcripts():
                    if not t.text: continue
                    if t.final: await inbox.put(("transcript", dict(text=t.text, partial=False)))
                    else: await send([("caption", dict(text=t.text, whose="worker", partial=True))])
            pump = asyncio.create_task(pump_t())

        async def stop_engine():
            nonlocal eng, pump
            if pump: pump.cancel(); pump = None
            if eng is not None:
                try: await eng.close()
                except Exception: pass
                eng = None

        async def reader():
            try:
                while True:
                    m = await ws.receive()
                    if m.get("type") == "websocket.disconnect": break
                    if m.get("bytes") is not None:
                        if audio_q.full():
                            try: audio_q.get_nowait()          # live audio: drop the oldest, never let a backlog build up
                            except asyncio.QueueEmpty: pass
                        audio_q.put_nowait(m["bytes"])
                    elif m.get("text") is not None:
                        d = json.loads(m["text"])
                        if d.get("type") == "barge_in": cancel.set()
                        await inbox.put((d.get("type"), d))
            except Exception: pass
            await inbox.put(("closed", None))

        async def feeder():
            """Mic audio goes straight to the engine. It used to wait in the turn loop behind play(), so anything
            said while the helper was talking (or greeting after the wake) arrived late, in one burst."""
            nonlocal restart_at
            while True:
                d = await audio_q.get()
                if eng is None or sess.state not in ("listening", "speaking", "showing", "confirming"): continue   # before a wake: dropped
                try: await eng.feed(d)
                except Exception as ex:           # the cloud voice session died (e.g. keepalive timeout): reconnect, at most once every 3 s
                    sess.gate.audit(sess.sid, worker, "voice_error", repr(ex)[:300])
                    await stop_engine()
                    if time.monotonic() - restart_at > 3:
                        restart_at = time.monotonic(); await start_engine()

        probe = speech_factory()
        await send([("config", dict(voice=getattr(probe, "kind", "browser"), pace=pace)), ("state", dict(state="resting", reason="connected"))])
        rt = asyncio.create_task(reader()); ft = asyncio.create_task(feeder())
        try:
            while True:
                try:
                    kind, d = await asyncio.wait_for(inbox.get(), idle_seconds)
                except asyncio.TimeoutError:
                    if sess.state == "listening" and not sess.pending_token:
                        sess.state = "resting"; await stop_engine(); await send([("state", dict(state="resting", reason="idle"))])
                    continue
                if kind == "closed": break
                try:
                    if kind == "audio":
                        if eng is not None and sess.state in ("listening", "speaking", "showing", "confirming"):   # before a wake: dropped
                            try: await eng.feed(d)
                            except Exception as ex:           # the cloud voice session died (e.g. keepalive timeout): reconnect, at most once every 3 s
                                sess.gate.audit(sess.sid, worker, "voice_error", repr(ex)[:300])
                                await stop_engine()
                                if time.monotonic() - restart_at > 3:
                                    restart_at = time.monotonic(); await start_engine()
                    elif kind in ("wake", "tap"): await start_engine(); await start_play(sess.wake())
                    elif kind == "barge_in":
                        if eng is not None: await eng.cancel()
                        await start_play(sess.barge_in())
                    elif kind == "ui_confirm": await start_play(sess.ui_confirm(d.get("draft_token")))
                    elif kind == "ui_decline": await start_play(sess.ui_decline(d.get("draft_token")))
                    elif kind == "transcript":
                        if d.get("partial"): await send([("caption", dict(text=d["text"], whose="worker", partial=True))])
                        else: await start_play(sess.utterance(d["text"]))
                    elif kind == "auth": pass
                except Exception as e:                    # never go blank, never guess
                    sess.gate.audit(sess.sid, worker, "error", repr(e))
                    await send([("state", dict(state="listening", reason="error")),
                                ("error", dict(code="internal", speakable="Sorry, I lost my place. Please say that again."))])
        except WebSocketDisconnect:
            pass
        finally:
            rt.cancel(); ft.cancel()
            if play_task is not None: play_task.cancel()
            await stop_engine()

    return app