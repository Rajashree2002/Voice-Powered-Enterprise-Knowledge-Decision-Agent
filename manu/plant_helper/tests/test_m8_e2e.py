"""End to end in a real browser against a real server: go offline mid-shift, finish a lockout-gated procedure,
queue a work order, come back, and see exactly one order land."""
import json, socket, threading, time, pytest
pw = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")
from plant_helper import gateway
from plant_helper.gateway_auth import make_token

SECRET = "e2e-secret-long-enough-for-hmac"


class Srv:
    def __init__(self, app, port):
        self.s = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        self.t = threading.Thread(target=self.s.run, daemon=True); self.t.start()
        while not self.s.started: time.sleep(0.05)
    def stop(self): self.s.should_exit = True; self.t.join(10)


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_offline_shift_with_lockout_gate_and_queued_work_order(fresh_db, tmp_path):
    db = fresh_db; port = free_port()
    machine = db.one("SELECT key FROM identifier WHERE kind='machine' AND key LIKE 'HMC-%' LIMIT 1")["key"]
    token = make_token(SECRET, "W-7", "technician")
    mk = lambda: gateway.create_app(db, secret=SECRET, pace=0, data_dir=tmp_path)
    srv = Srv(mk(), port)
    with pw.sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox", "--use-gl=swiftshader"]); ctx = b.new_context(); page = ctx.new_page()
        errs = []; page.on("pageerror", lambda e: errs.append(str(e)))
        page.goto(f"http://127.0.0.1:{port}/app/index.html?token={token}&machine={machine}&nowake")
        page.wait_for_function("window.__send !== undefined")
        # the bundle lands on the device while we are online
        idb = lambda: page.evaluate("""() => new Promise(r => { const q = indexedDB.open('plant-helper',1); q.onsuccess = () => { const g = q.result.transaction('kv').objectStore('kv').get('bundle'); g.onsuccess = () => r(g.result ? g.result.procedures.length : 0); }; q.onerror = () => r(-1); })""")
        for _ in range(60):
            if idb() > 0: break
            time.sleep(0.25)
        assert idb() > 0
        page.wait_for_function("navigator.serviceWorker.controller !== null", timeout=15000)
        srv.stop()                                                           # the plant network drops
        page.wait_for_function("document.getElementById('offbar').hidden === false", timeout=15000)
        line = lambda: page.evaluate("document.getElementById('line').textContent")
        say = lambda t: (page.evaluate("t => window.__send({type:'transcript', text:t, partial:false})", t), page.wait_for_timeout(250))
        say("E-204")
        assert "I am offline" in line() and "procedure for that" in line() and "E two zero four" in line()
        say("yes")
        assert line().startswith("Step 1") or "Step 1" in line()
        assert "I am offline" not in line()                                   # said once
        gated = None
        for _ in range(8):
            say("next")
            if page.evaluate("document.getElementById('gatebar').hidden") is False: gated = line(); break
        assert gated and "locked out and tagged" in gated                     # offline did not skip the lockout
        step_before = page.evaluate("document.getElementById('foot').textContent")
        say("next")                                                           # trying to push past the gate
        assert "locked out" in line() or "yes" in line().lower()
        assert page.evaluate("document.getElementById('foot').textContent") == step_before
        say("maybe I think yes but not sure"); assert "clear yes" in line()
        say("yes"); assert "Step" in line()                                   # gate lifted only by an explicit yes
        say("work order high"); assert "Shall I submit it" in line()
        say("yes"); assert "send it as soon as I am back online" in line()
        queue = lambda: page.evaluate("""() => new Promise(r => { const q = indexedDB.open('plant-helper',1); q.onsuccess = () => { const g = q.result.transaction('kv').objectStore('kv').get('queue'); g.onsuccess = () => r((g.result||[]).map(i => i.kind)); }; })""")
        assert sorted(queue()) == ["loto", "work_order"]
        assert db.one("SELECT COUNT(*) c FROM work_order")["c"] == 0           # nothing reached the server yet
        # reload while offline: the app shell still comes up from the service worker
        page.reload(); page.wait_for_function("window.__send !== undefined", timeout=15000)
        assert sorted(queue()) == ["loto", "work_order"]                      # the queue survived a reload
        srv = Srv(mk(), port)                                                 # connectivity returns
        for _ in range(80):
            if db.one("SELECT COUNT(*) c FROM work_order")["c"] == 1: break
            time.sleep(0.25)
        assert db.one("SELECT COUNT(*) c FROM work_order")["c"] == 1
        for _ in range(40):
            if queue() == []: break
            time.sleep(0.25)
        assert queue() == []
        assert db.one("SELECT 1 FROM audit WHERE event='submitted_offline'") and db.one("SELECT 1 FROM audit WHERE event='lockout_confirmed_offline'")
        b.close(); srv.stop()
    assert not errs, errs
