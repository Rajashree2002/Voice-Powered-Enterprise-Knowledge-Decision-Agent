"""Generate the demo's spoken lines with Gemini Live as a voice actor: the narrator (intro and closing) and the worker's questions.
Each line is checked against its transcript; lines that drift from the script are retried.
    .venv\\Scripts\\python.exe demo\\make_voices.py            -> demo/audio/<id>.wav and demo/audio/lines.json"""
import asyncio, json, os, pathlib, re, sys, wave
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
import common; common.load_env()
from google import genai
from google.genai import types
import step5_server

OUT = ROOT / "demo" / "audio"; OUT.mkdir(parents=True, exist_ok=True)
NARRATOR = dict(voice="Charon", style="Speak in a warm, calm Indian English accent, like a documentary narrator. Unhurried, friendly, clear.")
WORKER = dict(voice="Orus", style="You are a maintenance technician in a factory in Chennai, speaking naturally with an Indian accent, "
                                  "talking to a voice assistant on the shop floor. Natural, a little busy, not theatrical.")

LINES = {   # id: (who, text). The worker lines are exactly what the recorder types.
    "n_intro": ("narrator", "Every day, workers on the shop floor run into problems. And with gloves on and greasy hands, they can't stop "
                            "to look things up in a manual. So we built Manu: a voice-first manufacturing assistant that answers their questions, hands-free."),
    "n_close": ("narrator", "Every conversation, ticket and fix note reaches the supervisor's console. Manu: voice help at the machine."),
    "w_fault":   ("worker", "CNC machine-la spindle alarm varudhu, E-204. Enna pannanum?"),
    "w_history": ("worker", "Has E-204 happened before? What fixed it?"),
    "w_pics":    ("worker", "Show me the controller reset pictures."),
    "w_stock":   ("worker", "Check the stocks."),
    "w_order":   ("worker", "Order two chiller flow switches, SP-SW-11."),
    "w_fix":     ("worker", "I fixed it by replacing the flow switch and topping up the chiller oil."),
    "w_yes":     ("worker", "Yes."),
    "w_reset":   ("worker", "Alarm E-401 on the controller. How do I reset it?"),
    "w_next":    ("worker", "Done. Next step."),
}

def norm(t): return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()

async def speak(client, text, who):
    v = NARRATOR if who == "narrator" else WORKER
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"], output_audio_transcription=types.AudioTranscriptionConfig(),
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=v["voice"]))),
        system_instruction=f"You are a voice actor recording one line for a product video. {v['style']} "
                           "Read the user's text aloud exactly as written, word for word, once. Do not add, answer, greet or comment.")
    async with client.aio.live.connect(model=step5_server.MODEL, config=cfg) as s:
        await s.send_client_content(turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
        pcm, said = b"", ""
        async for m in s.receive():
            if m.data: pcm += m.data
            sc = m.server_content
            if sc and sc.output_transcription and sc.output_transcription.text: said += sc.output_transcription.text
            if sc and sc.turn_complete: break
    return pcm, said

def check(pcm, who):
    """Listen to a take with Gemini: what was said, and does the voice fit (worker: male, Indian accent)."""
    import io
    b = io.BytesIO()
    with wave.open(b, "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(pcm)
    c = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    r = None
    for model in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash"):      # each has its own daily quota
        try:
            r = c.models.generate_content(model=model, contents=[types.Part.from_bytes(data=b.getvalue(), mime_type="audio/wav"),
                "Line 1: transcribe this audio exactly. Line 2: the speaker's gender and accent country, e.g. 'male, Indian'."]); break
        except Exception as e: print("   checker", model, "unavailable:", str(e)[:60])
    if r is None: return "", True                                                        # no checker left: accept the take
    lines = [l.strip() for l in (r.text or "").strip().splitlines() if l.strip()]
    heard = re.sub(r"^(line 1:|transcript:)\s*", "", lines[0], flags=re.I) if lines else ""
    desc = " ".join(lines[1:]).lower()
    ok = who != "worker" or ("male" in desc and "female" not in desc and "india" in desc)
    return heard, ok

def trim_silence(pcm, thr=500):
    import array
    a = array.array("h", pcm); n = len(a); lead, tail = 0, n
    while lead < n and abs(a[lead]) < thr: lead += 1
    while tail > lead and abs(a[tail - 1]) < thr: tail -= 1
    lead = max(0, lead - 2400); tail = min(n, tail + 4800)          # keep 0.1 s before and 0.2 s after
    return a[lead:tail].tobytes()

async def main():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(api_version="v1alpha"))
    meta = {}
    only = set(sys.argv[1:])
    old = json.loads((OUT / "lines.json").read_text(encoding="utf-8")) if (OUT / "lines.json").exists() else {}
    for lid, (who, text) in LINES.items():
        if only and lid not in only and lid in old: meta[lid] = old[lid]; continue
        best = None
        for attempt in range(4):
            try: pcm, said = await speak(client, text, who)
            except Exception as e: print("   retry after:", str(e)[:80]); await asyncio.sleep(3); continue
            words, got = set(norm(text).split()), set(norm(said).split())
            score = len(words & got) / max(1, len(words))
            if score < 0.85 or who == "worker":          # short lines often come back without a transcript: check by listening
                heard, ok_voice = check(pcm, who)
                if score < 0.85: score = len(words & set(norm(heard).split())) / max(1, len(words)); said = said or heard
                if not ok_voice: score = min(score, 0.5)
            if best is None or score > best[0]: best = (score, pcm, said)
            if score >= 0.85: break
        score, pcm, said = best; pcm = trim_silence(pcm)
        with wave.open(str(OUT / f"{lid}.wav"), "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(pcm)
        meta[lid] = dict(who=who, text=text, said=said.strip(), match=round(score, 2), seconds=round(len(pcm) / 48000, 2))
        print(f"{lid:10} {meta[lid]['seconds']:5}s  match {score:.2f}  heard: {said.strip()[:90]}")
        (OUT / "lines.json").write_text(json.dumps({**old, **meta}, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "lines.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace"); asyncio.run(main())
