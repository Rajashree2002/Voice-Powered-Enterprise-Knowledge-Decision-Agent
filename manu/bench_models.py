"""Compare time-to-first-audio across live models (text prompt in, so no mic/VAD involved).  python bench_models.py [model ...]"""
import asyncio, sys, time
from common import client, load_env

CANDIDATES = ["gemini-2.5-flash-native-audio-latest", "gemini-2.5-flash-native-audio-preview-12-2025",
              "gemini-3.1-flash-live-preview", "gemini-3.8-live", "gemini-4-live"]

async def once(c, model):
    from google.genai import types
    cfg = types.LiveConnectConfig(response_modalities=["AUDIO"])
    t0 = time.perf_counter()
    async with c.aio.live.connect(model=model, config=cfg) as s:
        conn = time.perf_counter() - t0
        t1 = time.perf_counter()
        await s.send_realtime_input(text="Say hello in one short sentence.")
        async for m in s.receive():
            sc = m.server_content
            if sc and sc.model_turn and any(p.inline_data for p in sc.model_turn.parts or []):
                return conn, time.perf_counter() - t1

async def main():
    load_env(); c = client()
    for model in (sys.argv[1:] or CANDIDATES):
        res = []
        for _ in range(3):
            try: res.append(await asyncio.wait_for(once(c, model), 30))
            except Exception as e: res.append(None); err = str(e)[:80]
        ok = [r for r in res if r]
        if ok: print(f"{model:50} connect {sum(r[0] for r in ok)/len(ok):.2f}s | first audio " + ", ".join(f"{r[1]:.2f}" for r in ok) + "s")
        else: print(f"{model:50} FAILED: {err}")

asyncio.run(main())
