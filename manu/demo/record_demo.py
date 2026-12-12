"""Record a walkthrough video of Manu on the deployed site with Playwright.

    .venv\\Scripts\\python.exe demo\\record_demo.py [--base https://...run.app] [--skip-console]

Every feature is driven through the real app: typed messages go to Gemini Live, which calls Manu's brain, exactly as
speech would. The worker app's access code is read from .env and sent in the background (it never appears on screen).
The console needs the admin password: the script stops on the sign-in page and waits for you to sign in yourself.
Saves the raw recording (demo/manu-demo.webm), Manu's voice on the same clock (demo/manu_audio.wav) and scene markers
(demo/markers.json). demo/edit_demo.py then cuts these into the 90-second video with narration and the worker's voice."""
import argparse, os, pathlib, re, shutil, sys, time
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "manu-demo.webm"            # raw screen recording (real time, no sound)
MARKS_OUT = HERE / "markers.json"        # what happened when, for the editor (seconds from the start of the video)
AUDIO_OUT = HERE / "manu_audio.wav"      # Manu's voice as the page played it, on the same clock
import json, wave, base64, array
LINES = json.loads((HERE / "audio" / "lines.json").read_text(encoding="utf-8")) if (HERE / "audio" / "lines.json").exists() else {}
T0 = None; MARKS = []; CHUNKS = []

def mark(kind, **kw):
    MARKS.append(dict(t=round(time.time() - T0, 3), kind=kind, **kw))

# Every sound buffer the page schedules at 24 kHz is Gemini's voice: copy it out with the time it will actually play.
AUDIO_TAP_JS = """(() => {
  const st = AudioBufferSourceNode.prototype.start;
  AudioBufferSourceNode.prototype.start = function (when, ...rest) {
    try { const b = this.buffer;
      if (b && b.sampleRate === 24000 && window.__manuPcm) {
        const at = Date.now() + Math.max(0, (when || 0) - this.context.currentTime) * 1000;
        const f = b.getChannelData(0), i16 = new Int16Array(f.length);
        for (let k = 0; k < f.length; k++) i16[k] = Math.max(-32768, Math.min(32767, f[k] * 32767));
        let s = ''; const u8 = new Uint8Array(i16.buffer);
        for (let k = 0; k < u8.length; k += 32768) s += String.fromCharCode.apply(null, u8.subarray(k, k + 32768));
        window.__manuPcm(btoa(s), at);
      } } catch (e) {}
    return st.call(this, when, ...rest);
  };
})();"""

def save_audio(total_secs):
    sr = 24000; track = array.array("i", [0]) * int((total_secs + 5) * sr)
    for b64, at_ms in CHUNKS:
        pcm = array.array("h"); pcm.frombytes(base64.b64decode(b64)); i = int((at_ms / 1000 - T0) * sr)
        for k, v in enumerate(pcm):
            if 0 <= i + k < len(track): track[i + k] += v
    out = array.array("h", (max(-32768, min(32767, v)) for v in track))
    with wave.open(str(AUDIO_OUT), "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr); w.writeframes(out.tobytes())

def env(key):
    m = re.search(rf"^{key}=(.*)$", (ROOT / ".env").read_text(encoding="utf-8"), re.M)
    return m.group(1).strip().strip('"').strip("'") if m else ""

# ---------- on-screen chapter labels and title cards (pointer-events:none, never covers the controls) ----------
LABEL_JS = """([n, title, sub]) => {
  let el = document.getElementById('__demo_label');
  if (!el) { el = document.createElement('div'); el.id = '__demo_label';
    el.style.cssText = 'position:fixed;left:24px;top:76px;z-index:2147483647;pointer-events:none;' +
      'background:rgba(7,11,8,.82);border:1px solid rgba(143,190,126,.45);border-radius:14px;padding:10px 18px;' +
      'font:500 15px Quicksand,system-ui,sans-serif;color:#E7F0E2;text-align:left;max-width:380px;box-shadow:0 8px 30px rgba(0,0,0,.4);transition:opacity .4s';
    (document.body || document.documentElement).appendChild(el); }
  el.innerHTML = (n ? '<span style="color:#8FBE7E;font-weight:600">' + n + '</span>&nbsp;&nbsp;' : '') + title +
    (sub ? '<div style="font-size:12.5px;color:#92A68C;margin-top:3px;font-weight:400">' + sub + '</div>' : '');
  el.style.opacity = title ? '1' : '0';
}"""
CARD_JS = """([title, sub]) => {
  let el = document.getElementById('__demo_card');
  if (!el) { el = document.createElement('div'); el.id = '__demo_card';
    el.style.cssText = 'position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;background:#070B08;transition:opacity .6s;pointer-events:none';
    document.documentElement.appendChild(el); }
  el.innerHTML = '<div style="text-align:center;font-family:Quicksand,system-ui,sans-serif"><div style="font-size:46px;color:#E7F0E2;font-weight:500">' + title +
    '</div><div style="margin-top:14px;font-size:19px;color:#92A68C;letter-spacing:.06em">' + sub + '</div></div>';
  el.style.opacity = '1';
}"""

def label(page, n, title, sub=""):
    mark("label", n=n, title=title)
    try: page.evaluate(LABEL_JS, [n, title, sub])
    except Exception: pass

def card(page, title, sub, secs):
    page.evaluate(CARD_JS, [title, sub]); mark("card", title=sub); page.wait_for_timeout(int(secs * 1000)); mark("card_end")
    page.evaluate("() => { const el = document.getElementById('__demo_card'); if (el) { el.style.opacity = '0'; setTimeout(() => el.remove(), 700); } }")
    page.wait_for_timeout(700)

# ---------- talking to Manu ----------
BUSY = ("thinking", "speaking", "speakshow")

def state(frame):
    return frame.evaluate("() => document.body.dataset.state || ''")

def wait_reply(frame, timeout=90, settle=1.6):
    """Wait for Manu to think and finish speaking: state leaves thinking/speaking and stays out for `settle` seconds."""
    end = time.time() + timeout; seen_busy = False; calm_since = None
    while time.time() < end:
        s = state(frame)
        if s in BUSY: seen_busy = True; calm_since = None
        elif seen_busy:
            calm_since = calm_since or time.time()
            if time.time() - calm_since >= settle: return True
        time.sleep(0.2)
    print("   (reply wait timed out; continuing)"); return False

def say(frame, text, hold=2.5, timeout=90, voice=None, scene=""):
    """Type a message the way a worker would, send it, wait for the spoken reply, then let the screen sit a moment.
    With a voice line, typing takes as long as the spoken line, so the editor can lay the voice over the typing."""
    box = frame.locator("#talkin")
    box.click(); box.fill("")
    secs = LINES.get(voice, {}).get("seconds") if voice else None
    delay = max(15, min(140, secs * 1000 / len(text))) if secs else 28
    mark("type", scene=scene, voice=voice, text=text)
    box.press_sequentially(text, delay=delay)
    box.press("Enter"); mark("enter", scene=scene)
    print("   worker:", text)
    wait_reply(frame, timeout); mark("done", scene=scene)
    try: print("   manu:  ", frame.locator("#line").inner_text(timeout=2000)[:140].replace("\n", " "))
    except Exception: pass
    frame.wait_for_timeout(int(hold * 1000))

def click_if(frame, selector, timeout=8000):
    try: frame.locator(selector).click(timeout=timeout); return True
    except PWTimeout: print("   (not shown:", selector, ")"); return False

# ---------- the walkthrough ----------
def worker_tour(page, base):
    """One case of every worker-side feature, in the order a technician would meet them."""
    print("1  intro"); page.goto(base + "/ui/?intro&machine=CNC-02"); mark("intro")
    page.wait_for_timeout(600); label(page, "", "")
    page.wait_for_timeout(10500); mark("intro_end")

    label(page, "1", "Fault help in your own language", "Tanglish question; the answer comes from the manual, with the page on screen")
    print("2  fault help"); say(page, "CNC machine-la spindle alarm varudhu, E-204. Enna pannanum?", hold=5, voice="w_fault", scene="fault")

    label(page, "2", "Past repairs", "What fixed this fault before: 240 closed work orders and approved technician notes")
    print("3  past repairs"); say(page, "Has E-204 happened before? What fixed it?", hold=6, voice="w_history", scene="history")

    label(page, "3", "Show the manual on demand", "Figures from the manuals; tap one to zoom")
    print("4  show figures"); say(page, "Show me the controller reset pictures.", hold=2, voice="w_pics", scene="pics")
    if click_if(page, "#docimg", 5000):
        mark("zoom"); page.wait_for_timeout(2500); page.keyboard.press("Escape"); page.wait_for_timeout(800); mark("zoom_end")
    page.wait_for_timeout(1500)

    label(page, "4", "Stock check", "Every spare part below its minimum, worst first")
    print("5  stock"); say(page, "Check the stocks.", hold=5, voice="w_stock", scene="stock")

    label(page, "5", "Purchase request", "Read back on a card; raised only after a tap or a yes. The raised card closes itself in 5 seconds")
    print("6  purchase request"); say(page, "Order two chiller flow switches, SP-SW-11.", hold=2, voice="w_order", scene="order")
    if click_if(page, "#tkyes", 10000):
        mark("tap", scene="order"); wait_reply(page, 60); page.wait_for_timeout(6500); mark("ticket_closed")   # the raised card counts down 5 s and closes

    label(page, "6", "Capture a technician's fix", "Saved as a fix note; used only after an admin approves it")
    print("7  fix note"); say(page, "I fixed it by replacing the flow switch and topping up the chiller oil.", hold=2, voice="w_fix", scene="fix")
    say(page, "Yes.", hold=4, voice="w_yes", scene="fix_yes")

    label(page, "7", "Step-by-step procedure", "Controller reset for alarm E-401, one step at a time, safety steps first")
    print("8  procedure"); say(page, "Alarm E-401 on the controller. How do I reset it?", hold=2, voice="w_reset", scene="proc")
    say(page, "Yes.", hold=3, voice="w_yes", scene="proc_yes")
    for n in range(2, 10):
        label(page, "7", f"Step-by-step procedure · step {n} of 9", "The worker says when each step is done")
        say(page, "Done. Next step.", hold=3, voice="w_next", scene=f"step{n}")
    label(page, "8", "Fault ticket, confirmed by voice", "The last step raises a work order: read back, then submitted on a clear yes")
    say(page, "Yes.", hold=6.5, voice="w_yes", scene="wo_yes")

    label(page, "9", "Latency readout", "Top bar: time from the end of your sentence to Manu's reply, and lookup time")
    page.wait_for_timeout(4000)

    label(page, "10", "Transcript", "Everything said in this conversation")
    print("9  transcript"); mark("transcript")
    if click_if(page, "#btntr"):
        page.wait_for_timeout(6000); click_if(page, "#trx", 3000)
    page.wait_for_timeout(800)

    label(page, "11", "End the conversation", "One tap releases the microphone")
    print("10 end"); mark("end"); click_if(page, "#btnend"); page.wait_for_timeout(3000)

def phone_tour(page, base):
    """The same app on a phone screen, shown in a phone-sized frame (same site, so the access cookie applies)."""
    print("13 phone")
    phone_html = f"""<!doctype html><html><head><meta charset="utf-8"><title>Manu on a phone</title></head>
<body style="margin:0;height:100vh;display:grid;place-items:center;background:radial-gradient(circle at 50% 40%,#13201a,#050806)">
<div style="padding:12px;border-radius:44px;background:#111;box-shadow:0 0 0 2px #2a2f2b,0 30px 80px rgba(0,0,0,.6)">
<iframe id="ph" src="{base}/ui/?nointro&machine=CNC-02" allow="microphone; autoplay" style="width:375px;height:640px;border:0;border-radius:34px;display:block;background:#070B08"></iframe></div></body></html>"""
    page.route(base + "/__phone_demo", lambda r: r.fulfill(status=200, content_type="text/html; charset=utf-8", body=phone_html))
    page.goto(base + "/__phone_demo"); page.wait_for_timeout(3000); mark("phone")
    label(page, "12", "Built for the shop floor phone", "The same assistant, phone layout")
    ph = page.frame_locator("#ph")
    fr = page.frame(url=re.compile(r"/ui/\?nointro"))
    box = ph.locator("#talkin"); box.click(); box.press_sequentially("Check the stocks.", delay=30); box.press("Enter")
    if fr: wait_reply(fr, 90)
    page.wait_for_timeout(5000); mark("phone_end")

def console_tour(page, base):
    print("11 console")
    page.goto(base + "/console/"); page.wait_for_timeout(1200)
    label(page, "13", "Admin console", "Please sign in now in this window (the recording waits)")
    print("   >>> waiting for you to sign in to the console in the browser window (up to 4 minutes)")
    try: page.wait_for_selector("#app:not([hidden])", timeout=240000)
    except PWTimeout: print("   no sign-in; skipping the console"); return
    mark("console")
    tour = [("overview", "13", "Console overview", "Sessions, tickets, confirmations and documents at a glance", 7),
            ("live", "14", "Live view", "Every turn, confirmation and ticket from the worker app, as it happens", 6),
            ("metrics", "15", "Pilot metrics", "Languages, outcomes, time to first reply, tokens and cost; CSV and JSON export", 7),
            ("fixnotes", "16", "Fix notes: admin review", "Approve the technician's note so Manu can use it in past repairs", 3)]
    for key, n, title, sub, secs in tour:
        click_if(page, f"#nav button[data-k='{key}']"); label(page, n, title, sub); mark("nav", key=key); page.wait_for_timeout(secs * 1000)
    if click_if(page, "button[data-a='fixapprove']", 5000): mark("approve"); page.wait_for_timeout(3500)
    for key, n, title, sub, secs in [("procedures", "17", "Procedures", "What Manu is allowed to read out, step by step", 5),
                                     ("audit", "18", "Audit log", "Append-only record of every confirmation and ticket", 5)]:
        click_if(page, f"#nav button[data-k='{key}']"); label(page, n, title, sub); mark("nav", key=key); page.wait_for_timeout(secs * 1000)
    mark("console_end")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="https://manu-550888351592.asia-south1.run.app")
    ap.add_argument("--skip-console", action="store_true")
    a = ap.parse_args(); base = a.base.rstrip("/")
    vids = HERE / "_video"; shutil.rmtree(vids, ignore_errors=True)
    with sync_playwright() as p:
        b = p.chromium.launch(headless=False, args=["--autoplay-policy=no-user-gesture-required", "--window-size=1296,820",
                                                    "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"])
        ctx = b.new_context(viewport={"width": 1280, "height": 720}, record_video_dir=str(vids), record_video_size={"width": 1280, "height": 720},
                            permissions=["microphone"])
        code = env("MANU_ACCESS_CODE")
        if code:                                                       # the access code, sent in the background (never on screen)
            r = ctx.request.post(base + "/access", form={"code": code, "next": "/ui/"}, max_redirects=0)
            print("access:", "ok" if r.status in (302, 303) else f"failed ({r.status})")
        ctx.expose_function("__manuPcm", lambda b64, at: CHUNKS.append((b64, at)))
        ctx.add_init_script(AUDIO_TAP_JS)
        global T0
        page = ctx.new_page(); T0 = time.time()                         # the video starts with the page
        page.goto(base + "/console/")                                   # any page on the site, for the title card
        card(page, "Manu", "your manufacturing assistant · a voice walkthrough", 4)
        worker_tour(page, base)
        phone_tour(page, base)
        if not a.skip_console: console_tour(page, base)
        label(page, "", "")
        card(page, "Manu", "voice help at the machine · safe actions · a console for the office", 4)
        total = time.time() - T0
        video = page.video; ctx.close(); b.close()
        src = pathlib.Path(video.path())
    shutil.move(str(src), OUT); shutil.rmtree(vids, ignore_errors=True)
    MARKS_OUT.write_text(json.dumps(MARKS, ensure_ascii=False, indent=1), encoding="utf-8")
    save_audio(total); print("markers:", MARKS_OUT, " Manu audio:", AUDIO_OUT, f"({len(CHUNKS)} chunks)")
    print("\nvideo saved:", OUT, f"({OUT.stat().st_size // 1024} KB)")

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace"); main()
