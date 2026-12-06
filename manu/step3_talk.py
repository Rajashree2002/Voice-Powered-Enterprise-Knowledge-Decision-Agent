"""Step 3: talk to the model out loud in the terminal. USE HEADPHONES (or the mic hears the speaker).
   python step3_talk.py            (picks a model for you)
   python step3_talk.py MODEL_NAME (or set LIVE_MODEL in .env)
Speak; it answers in voice. Prints what you said, what it said, and
"first sound N s after your last word". Ctrl+C to stop."""
import asyncio, os, sys, time
import sounddevice as sd
from common import client, load_env

IN_RATE, OUT_RATE, CHUNK = 16000, 24000, 800      # 50 ms of mic audio per message
DEFAULT_MODEL = "gemini-3.8-live"                 # measured ~0.45s to first audio vs ~1.25s for the 12-2025 native-audio model
SILENCE_MS = 400                                  # pause that ends your turn (lower = faster, but may cut you off mid-sentence)

def pick(c):
    names = [m.name.removeprefix("models/") for m in c.models.list() if "bidiGenerateContent" in (m.supported_actions or [])]
    if not names: sys.exit("No live models for this key. Run step1_list_models.py")
    for want in ("native-audio", "live"):
        for n in sorted(names, reverse=True):
            if want in n: return n
    return sorted(names)[-1]

async def main():
    load_env(); c = client()
    from google.genai import types
    model = (sys.argv[1] if len(sys.argv) > 1 else "") or os.environ.get("LIVE_MODEL") or DEFAULT_MODEL
    print("model:", model)
    aad = types.AutomaticActivityDetection(                    # how fast it decides you stopped talking
        end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
        silence_duration_ms=SILENCE_MS, prefix_padding_ms=100)
    cfg = types.LiveConnectConfig(
        response_modalities=["AUDIO"],
        realtime_input_config=types.RealtimeInputConfig(automatic_activity_detection=aad),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore"))))

    loop = asyncio.get_running_loop()
    mic_q: asyncio.Queue = asyncio.Queue(maxsize=40)          # drop-oldest, never block the audio thread
    play = bytearray()                                         # bytes waiting to be played

    def on_mic(indata, frames, t, status):
        def put():
            if mic_q.full(): mic_q.get_nowait()
            mic_q.put_nowait(bytes(indata))
        loop.call_soon_threadsafe(put)

    def on_out(outdata, frames, t, status):
        n = len(outdata)
        take = bytes(play[:n]); del play[:n]
        outdata[:len(take)] = take
        if len(take) < n: outdata[len(take):] = b"\x00" * (n - len(take))

    state = {"last_heard": None, "first_done": False, "you": "", "bot": ""}

    async with c.aio.live.connect(model=model, config=cfg) as s:
        print("connected. Speak now (Ctrl+C to stop).\n")

        async def send_mic():
            while True:
                data = await mic_q.get()
                await s.send_realtime_input(audio=types.Blob(data=data, mime_type=f"audio/pcm;rate={IN_RATE}"))

        async def receive():
            while True:
                async for m in s.receive():
                    sc = m.server_content
                    if not sc: continue
                    if sc.interrupted: play.clear()
                    if sc.input_transcription and sc.input_transcription.text:
                        state["you"] += sc.input_transcription.text
                        state["last_heard"] = time.perf_counter(); state["first_done"] = False
                    if sc.model_turn:
                        for p in sc.model_turn.parts or []:
                            if p.inline_data and p.inline_data.data:
                                if not state["first_done"] and state["last_heard"]:
                                    print(f"   [first sound {time.perf_counter()-state['last_heard']:.2f}s after your last word]")
                                state["first_done"] = True
                                play.extend(p.inline_data.data)
                    if sc.output_transcription and sc.output_transcription.text: state["bot"] += sc.output_transcription.text
                    if sc.turn_complete:
                        if state["you"].strip(): print("you:", state["you"].strip())
                        if state["bot"].strip(): print("bot:", state["bot"].strip(), "\n")
                        state["you"] = state["bot"] = ""

        with sd.RawInputStream(samplerate=IN_RATE, channels=1, dtype="int16", blocksize=CHUNK, latency="low", callback=on_mic), \
             sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16", latency="low", callback=on_out):
            await asyncio.gather(send_mic(), receive())

try:
    asyncio.run(main())
except KeyboardInterrupt:
    print("\nstopped.")
