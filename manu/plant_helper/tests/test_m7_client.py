"""Client wake + voice logic in a real browser with mocked mic/recognition APIs."""
import functools, http.server, threading
from pathlib import Path
import pytest
pw = pytest.importorskip("playwright.sync_api")
CLIENT = Path(__file__).resolve().parent.parent / "client"


@pytest.fixture(scope="module")
def page():
    class Q(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Q, directory=str(CLIENT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox"]); pg = b.new_page()
        pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/harness.html")
        yield pg
        b.close()
    srv.shutdown()


def test_tap_button_and_word_all_wake_once_per_breath(page):
    r = page.evaluate("""async () => {
      const { createWake } = await import('/wake.js'); const wakes = [];
      let h; const fake = () => ({ on:(e,f)=>{ if(e==='detect') h=f; }, load:async()=>{}, start:async()=>{}, stop:async()=>{} });
      const w = createWake({ onWake: x => wakes.push(x.via), detectorFactory: fake, cooldownMs: 300 });
      await w.listen();
      document.body.click(); document.body.click();                         // double tap -> one wake
      await new Promise(r=>setTimeout(r,350));
      window.dispatchEvent(new KeyboardEvent('keydown',{key:'MediaPlayPause'}));   // bluetooth button
      await new Promise(r=>setTimeout(r,350));
      h({keyword:'hey_mycroft',score:.9});                                   // on-device word
      const i=document.createElement('input'); document.body.appendChild(i); i.focus();
      await new Promise(r=>setTimeout(r,350));
      i.dispatchEvent(new KeyboardEvent('keydown',{key:' ',bubbles:true}));  // typing a space in the text box must NOT wake
      const out = { wakes, mode: w.mode }; w.close(); return out; }""")
    assert r["wakes"] == ["tap", "button", "word"] and r["mode"] == "word"


def test_mic_or_model_failure_falls_back_to_tap_only(page):
    r = page.evaluate("""async () => {
      const { createWake } = await import('/wake.js'); const wakes=[];
      const bad = () => ({ on(){}, load:async()=>{ throw new Error('no mic'); }, start:async()=>{}, stop:async()=>{} });
      const w = createWake({ onWake:x=>wakes.push(x.via), detectorFactory:bad, cooldownMs:10 });
      const ok = await w.listen(); document.body.click(); await new Promise(r=>setTimeout(r,20));
      const out={ok, mode:w.mode, wakes}; w.close(); return out; }""")
    assert r == {"ok": False, "mode": "tap-only", "wakes": ["tap"]}


def test_browser_voice_sends_partials_final_and_barges_in(page):
    r = page.evaluate("""async () => {
      const { browserVoice } = await import('/voice.js'); const sent=[]; let inst, cancelled=0, spoken=[];
      class SR { constructor(){ inst=this; } start(){} stop(){} }
      const synth = { cancel:()=>cancelled++, speak:u=>spoken.push(u.text) };
      class U { constructor(t){ this.text=t; } }
      const v = browserVoice({ send:o=>sent.push(o), SR, synth, Utter:U, lang:'ta' });
      v.start(); const res = (txt, fin) => ({ resultIndex:0, results:[Object.assign([{transcript:txt}],{isFinal:fin})] });
      v.say('Step one.');                                   // agent starts speaking
      inst.onresult(res('stop the',false));                 // worker talks over it -> barge in
      inst.onresult(res('stop the spindle',true));
      return { lang: inst.lang, sent, cancelled, spoken }; }""")
    assert r["lang"] == "ta-IN"
    assert [s["type"] for s in r["sent"]] == ["barge_in", "transcript", "transcript"]
    assert r["sent"][1]["partial"] is True and r["sent"][2] == {"type": "transcript", "text": "stop the spindle", "partial": False}
    assert r["cancelled"] == 1 and r["spoken"] == ["Step one."]


def test_no_speech_recognition_is_reported_not_faked(page):
    assert page.evaluate("""async () => { const { browserVoice } = await import('/voice.js'); const v = browserVoice({ send(){}, SR:null }); return [v.available, v.start()]; }""") == [False, False]
