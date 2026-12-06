"""False-accept harness for the on-device wake word.

    python -m plant_helper.tools.false_accept RECORDINGS_DIR [--keyword hey_mycroft] [--threshold 0.6]
    python -m plant_helper.tools.false_accept --synthetic 600          # 10 min of synthetic noise (smoke only)

Runs the *same* openWakeWord pipeline the client uses (headless Chromium + onnxruntime-web), frame by frame
over every .wav/.flac/.mp3 in the folder, and counts detections. Audio that contains no wake phrase is the
point: every detection is a false accept. Reports false accepts per hour. Synthetic noise proves the harness
runs; it says nothing about a real plant. Record real shifts (press, compressor, a radio, people talking
Tamil/Hindi/English) and run those.
"""
import argparse, base64, functools, http.server, json, subprocess, sys, threading
from pathlib import Path
import numpy as np

CLIENT = Path(__file__).resolve().parent.parent / "client"
FRAME = 1280
REFRACTORY_FRAMES = 25            # 2 s, same as the client cooldown


def load_audio(path: Path) -> np.ndarray:
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype=np.float32)


def synthetic(seconds: int, seed: int = 0) -> np.ndarray:
    r = np.random.default_rng(seed); n = 16000 * seconds; t = np.arange(n) / 16000
    white = r.normal(0, .05, n)
    hum = .08 * np.sin(2 * np.pi * 50 * t) + .05 * np.sin(2 * np.pi * 150 * t)
    bursts = (r.random(n // 8000) > .9).repeat(8000)[:n] * r.normal(0, .3, n)      # impacts
    return np.clip(white + hum + bursts, -1, 1).astype(np.float32)


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass


def run(audios: dict, keyword="hey_mycroft", threshold=0.6) -> dict:
    from playwright.sync_api import sync_playwright
    h = functools.partial(_Quiet, directory=str(CLIENT)); srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start(); port = srv.server_address[1]
    results = {}
    with sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-gl=swiftshader"]); pg = b.new_page()
        pg.on("pageerror", lambda e: print("page error:", e, file=sys.stderr))
        pg.goto(f"http://127.0.0.1:{port}/harness.html"); pg.wait_for_function("typeof window.makeEngine === 'function'", timeout=30000)
        pg.evaluate("""async ([kw, base, th]) => { window.TH = th; await window.makeEngine(kw, base); }""", [keyword, f"http://127.0.0.1:{port}/vendor/oww/models", threshold])
        for name, a in audios.items():
            scores = []; pg.evaluate('window.reset()')
            for i in range(0, len(a) - FRAME + 1, FRAME * 200):
                chunk = a[i:i + FRAME * 200]
                scores += pg.evaluate("async (b64) => await window.score(b64, '%s')" % keyword, base64.b64encode(chunk.tobytes()).decode())
            sc = np.array(scores); hits = 0; last = -10**9; at = []     # detections come from the engine itself (VAD-gated, warmed up)
            for i in pg.evaluate("window.hits()"):
                if i - last >= REFRACTORY_FRAMES: hits += 1; at.append(round(i * FRAME / 16000, 2)); last = i
            hours = len(a) / 16000 / 3600
            results[name] = dict(seconds=round(len(a) / 16000, 1), max_score=round(float(sc.max()) if len(sc) else 0, 4),
                                 false_accepts=hits, at_seconds=at[:20], per_hour=round(hits / hours, 2) if hours else None)
        b.close()
    srv.shutdown(); return results


def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("folder", nargs="?"); ap.add_argument("--keyword", default="hey_mycroft")
    ap.add_argument("--threshold", type=float, default=0.6); ap.add_argument("--synthetic", type=int, default=0)
    a = ap.parse_args(argv); audios = {}
    if a.synthetic: audios["synthetic_noise"] = synthetic(a.synthetic)
    if a.folder:
        for f in sorted(Path(a.folder).iterdir()):
            if f.suffix.lower() in (".wav", ".flac", ".mp3", ".m4a", ".ogg"): audios[f.name] = load_audio(f)
    if not audios: ap.error("give a folder of recordings or --synthetic N")
    res = run(audios, a.keyword, a.threshold); tot_s = sum(v["seconds"] for v in res.values()); tot_h = sum(v["false_accepts"] for v in res.values())
    print(json.dumps(res, indent=1)); print(f"TOTAL {tot_s/3600:.2f} h audio, {tot_h} false accepts, {tot_h/(tot_s/3600) if tot_s else 0:.2f}/h at threshold {a.threshold}")
    return res


if __name__ == "__main__": main()
