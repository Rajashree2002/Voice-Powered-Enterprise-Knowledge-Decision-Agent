"""Step 2: open a live session, ask for one short spoken sentence, save it as reply.wav, print the timings.
   python step2_connect.py            (picks a model for you)
   python step2_connect.py MODEL_NAME (or set LIVE_MODEL in .env)"""
import asyncio, os, sys, time, wave
from common import client, load_env

def pick(c):
    names = [m.name.removeprefix("models/") for m in c.models.list() if "bidiGenerateContent" in (m.supported_actions or [])]
    if not names: sys.exit("No live models for this key. Run step1_list_models.py")
    for want in ("native-audio", "live"):                         # prefer the native-audio models
        for n in sorted(names, reverse=True):
            if want in n: return n
    return sorted(names)[-1]

async def main():
    load_env(); c = client()
    from google.genai import types
    model = (sys.argv[1] if len(sys.argv) > 1 else "") or os.environ.get("LIVE_MODEL") or pick(c)
    print("model:", model)
    cfg = types.LiveConnectConfig(response_modalities=["AUDIO"], output_audio_transcription=types.AudioTranscriptionConfig(),
                                  speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore"))))
    audio, said, t0 = bytearray(), "", time.perf_counter(); first = None
    async with c.aio.live.connect(model=model, config=cfg) as s:
        print(f"connected in {time.perf_counter()-t0:.2f}s")
        t1 = time.perf_counter()
        await s.send_realtime_input(text="Say hello to the shop floor team in one short sentence.")
        async for m in s.receive():
            sc = m.server_content
            if not sc: continue
            if sc.model_turn:
                for p in sc.model_turn.parts or []:
                    if p.inline_data and p.inline_data.data:
                        if first is None: first = time.perf_counter() - t1
                        audio += p.inline_data.data
            if sc.output_transcription and sc.output_transcription.text: said += sc.output_transcription.text
            if sc.turn_complete: break
    print(f"first audio after {first:.2f}s" if first else "no audio came back")
    print("it said:", said.strip())
    if audio:
        with wave.open("reply.wav", "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(bytes(audio))
        print(f"saved reply.wav ({len(audio)/48000:.1f}s of audio). Double-click it to listen.")

asyncio.run(main())
