"""Cut the raw recording into the ~100-second demo, with sound.

    .venv\\Scripts\\python.exe demo\\edit_demo.py [--offset 0.0] [--plan]

Inputs (from record_demo.py and make_voices.py): demo/manu-demo.webm, demo/markers.json, demo/manu_audio.wav, demo/audio/*.wav.
Output: demo/manu-demo-90s.mp4.
- The narrator speaks over the title card and intro, and again over the console.
- The worker's voice plays while the question is being typed (typing was timed to the voice line).
- Manu's real voice plays with each answer and fades out where the answer is cut short.
- Waiting time (Manu thinking, the console sign-in) is cut out; the procedure steps play as a quick montage.
--plan prints the cut list and the length without rendering. --offset shifts all markers if the picture and sound drift."""
import argparse, json, pathlib, subprocess, sys, wave
import numpy as np
import imageio_ffmpeg

HERE = pathlib.Path(__file__).resolve().parent
SR = 24000
FF = imageio_ffmpeg.get_ffmpeg_exe()

# How much of each answer to keep (seconds of Manu speaking). Tune these to hit the target length.
KEEP = dict(fault=3.5, history=3.0, pics=1.8, stock=2.5, order=2.2, fix=2.2, fix_yes=1.2, proc=2.5, proc_yes=2.5, wo_yes=2.5)
STEP_SECS = 0.55          # each procedure step in the montage
CONSOLE_SECS = 1.25       # each console page
TARGET = 100

def load_wav(p):
    with wave.open(str(p), "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1, p
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768

def tempo(p, factor):
    """The narrator line, sped up by `factor` without changing pitch."""
    if abs(factor - 1) < 0.01: return load_wav(p)
    out = HERE / "_tmp_tempo.wav"
    subprocess.run([FF, "-y", "-loglevel", "error", "-i", str(p), "-filter:a", f"atempo={factor:.3f}", "-ar", str(SR), "-ac", "1", str(out)], check=True)
    a = load_wav(out); out.unlink(); return a

class Cut:
    def __init__(s, a, b, speed=1.0, manu=False, fade_out=0.1, voice=None, voice_at=0.0, name=""):
        s.a, s.b, s.speed, s.manu, s.fade_out, s.voice, s.voice_at, s.name = a, max(b, a + 0.2), speed, manu, fade_out, voice, voice_at, name
    @property
    def dur(s): return (s.b - s.a) / s.speed

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--offset", type=float, default=0.0); ap.add_argument("--plan", action="store_true")
    a = ap.parse_args()
    marks = json.loads((HERE / "markers.json").read_text(encoding="utf-8"))
    for m in marks: m["t"] += a.offset
    manu = load_wav(HERE / "manu_audio.wav")

    def find(kind, scene=None, after=-1.0, **kw):
        for m in marks:
            if m["kind"] == kind and m["t"] > after and (scene is None or m.get("scene") == scene) and all(m.get(k) == v for k, v in kw.items()):
                return m["t"]
        return None

    def first_audio(t, limit=40):
        """When Manu's voice starts after time t (50 ms windows over a small threshold)."""
        i, end, win = int(t * SR), min(len(manu), int((t + limit) * SR)), SR // 20
        while i + win < end:
            if np.sqrt(np.mean(manu[i:i + win] ** 2)) > 0.01: return i / SR
            i += win
        return t + 1.5

    cuts = []
    # 1. title card and intro, under the intro narration
    c0, intro, q1 = find("card"), find("intro"), find("type", "fault")
    narr = load_wav(HERE / "audio" / "n_intro.wav")
    avail = (q1 - intro) + 3.0                                   # intro section with a 3 s title card
    factor = min(1.15, max(1.0, (len(narr) / SR + 0.8) / avail))
    narr = tempo(HERE / "audio" / "n_intro.wav", factor)
    card_secs = min(6.0, max(2.5, len(narr) / SR + 0.8 - (q1 - intro)))
    cuts.append(Cut(c0, c0 + card_secs, name="title card"))
    cuts.append(Cut(intro, q1 - 0.3, name="intro"))

    def ask(scene, keep, voice):
        """Typing (with the worker's voice), then the start of Manu's answer."""
        ty, en, dn = find("type", scene), find("enter", scene), find("done", scene)
        if ty is None: print("   missing scene", scene); return None
        q = Cut(ty - 0.3, en + 0.25, voice=voice, voice_at=0.3, name=f"{scene}: question")
        vs = len(load_wav(HERE / "audio" / f"{voice}.wav")) / SR            # typing ran slower than the voice: speed the picture up
        if q.dur > vs + 0.9: q.speed = q.dur / (vs + 0.9)
        cuts.append(q)
        fa = first_audio(en)
        end = min(dn or fa + keep, fa + keep)
        cuts.append(Cut(fa - 0.35, end, manu=True, fade_out=0.4 if end < (dn or 0) - 1 else 0.1, name=f"{scene}: answer"))
        return fa

    ask("fault", KEEP["fault"], "w_fault")
    ask("history", KEEP["history"], "w_history")
    ask("pics", KEEP["pics"], "w_pics")
    z = find("zoom")
    if z: cuts.append(Cut(z, z + 1.2, name="zoom"))
    ask("stock", KEEP["stock"], "w_stock")
    ask("order", KEEP["order"], "w_order")
    tap = find("tap", "order")
    if tap: cuts.append(Cut(tap - 0.2, tap + 7.5, speed=2.2, name="tap yes, card counts down and closes"))
    ask("fix", KEEP["fix"], "w_fix")
    ask("fix_yes", KEEP["fix_yes"], "w_yes")
    ask("proc", KEEP["proc"], "w_reset")
    ask("proc_yes", KEEP["proc_yes"], "w_yes")
    ty2, en2 = find("type", "step2"), find("enter", "step2")      # "Done. Next step." once, then the steps fly by
    if ty2:
        q = Cut(ty2 - 0.3, en2 + 0.25, voice="w_next", voice_at=0.3, name="step2: question")
        vs = len(load_wav(HERE / "audio" / "w_next.wav")) / SR
        if q.dur > vs + 0.9: q.speed = q.dur / (vs + 0.9)
        cuts.append(q)
    for n in range(2, 10):
        en = find("enter", f"step{n}")
        if en: fa = first_audio(en); cuts.append(Cut(fa + 0.2, fa + 0.2 + STEP_SECS, name=f"step {n}"))
    ask("wo_yes", KEEP["wo_yes"], "w_yes")
    t = find("transcript")
    if t: cuts.append(Cut(t + 0.6, t + 2.2, name="transcript"))
    pe = find("phone_end")
    if pe: cuts.append(Cut(pe - 2.0, pe, name="phone"))
    con = find("console")
    console_at = None
    if con:
        for m in marks:
            if m["kind"] in ("nav", "approve") and m["t"] >= con:
                cuts.append(Cut(m["t"] + 0.3, m["t"] + 0.3 + CONSOLE_SECS, name="console " + m.get("key", "approve")))
        console_at = len(cuts) - sum(1 for m in marks if m["kind"] in ("nav", "approve") and m["t"] >= con)
    last = [m["t"] for m in marks if m["kind"] == "card"][-1]
    cuts.append(Cut(last, last + 2.6, name="end card"))

    # timeline
    pos, starts = 0.0, []
    for c in cuts: starts.append(pos); pos += c.dur
    total = pos
    for c, s in zip(cuts, starts): print(f"{s:6.1f}s  {c.dur:4.1f}s  {c.name}")
    print(f"total {total:.1f} s (target {TARGET})", "" if total <= TARGET + 3 else " <- over: lower KEEP / STEP_SECS")
    if a.plan: return

    # sound
    mix = np.zeros(int((total + 1) * SR), np.float32)
    def put(x, at, gain=1.0):
        i = int(at * SR); n = min(len(x), len(mix) - i)
        if n > 0: mix[i:i + n] += x[:n] * gain
    for c, s in zip(cuts, starts):
        if c.manu:
            x = manu[int(c.a * SR):int(c.b * SR)].copy(); fi, fo = int(0.04 * SR), int(c.fade_out * SR)
            if len(x) > fi + fo: x[:fi] *= np.linspace(0, 1, fi); x[-fo:] *= np.linspace(1, 0, fo)
            put(x, s)
        if c.voice: put(load_wav(HERE / "audio" / f"{c.voice}.wav"), s + c.voice_at)
    put(narr, 0.4)
    if console_at is not None: put(load_wav(HERE / "audio" / "n_close.wav"), starts[console_at] + 0.3)
    peak = np.abs(mix).max() or 1; mix = mix * min(1.0, 0.92 / peak)
    snd = HERE / "_mix.wav"
    with wave.open(str(snd), "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((mix * 32767).astype(np.int16).tobytes())

    # picture
    parts = [f"[0:v]trim=start={c.a:.3f}:end={c.b:.3f},setpts=(PTS-STARTPTS)/{c.speed}[v{i}]" for i, c in enumerate(cuts)]
    graph = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(len(cuts))) + f"concat=n={len(cuts)}:v=1:a=0,fps=30,format=yuv420p[v]"
    out = HERE / "manu-demo-90s.mp4"
    subprocess.run([FF, "-y", "-loglevel", "error", "-i", str(HERE / "manu-demo.webm"), "-i", str(snd), "-filter_complex", graph,
                    "-map", "[v]", "-map", "1:a", "-c:v", "libx264", "-crf", "20", "-preset", "medium", "-c:a", "aac", "-b:a", "160k",
                    "-shortest", "-movflags", "+faststart", str(out)], check=True)
    snd.unlink()
    print("saved", out, f"({out.stat().st_size // 1024} KB, {total:.1f} s)")

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace"); main()
