"""The on-device runner must say exactly what the server's runner says, gate included, for every approved procedure."""
import functools, http.server, threading, json
from pathlib import Path
import pytest
pw = pytest.importorskip("playwright.sync_api")
from starlette.testclient import TestClient
from plant_helper import gateway
from plant_helper.gateway_auth import make_token
from plant_helper.runner import Runner

CLIENT = Path(__file__).resolve().parent.parent / "client"
SCRIPT = ["start", "next", "repeat", "more", "next", "back", "fail", "next", "lockout", "next", "next", "fail", "next", "next", "next", "next", "next", "next", "next", "next"]


def server_trace(proc):
    r = Runner(proc); out = []
    for c in SCRIPT:
        b = {"start": r.start, "next": r.next, "repeat": r.repeat, "more": r.more, "back": r.back, "fail": r.failed, "lockout": r.lockout_confirmed}[c]() if (c != "lockout" or r.pending) else r.next()
        out.append([b.speak, b.gate["ref"] if b.gate else None, bool(b.ended)])
    return out


def test_every_procedure_walks_identically(fresh_db, tmp_path):
    secret = "parity-secret-long-enough-xx"
    c = TestClient(gateway.create_app(fresh_db, secret=secret, pace=0, data_dir=tmp_path))
    bundle = c.get("/offline/bundle", headers={"Authorization": "Bearer " + make_token(secret, "W", "technician")}).json()
    assert len(bundle["procedures"]) >= 5
    class Q(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a): pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Q, directory=str(CLIENT)))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with pw.sync_playwright() as p:
        b = p.chromium.launch(args=["--no-sandbox"]); pg = b.new_page(); pg.goto(f"http://127.0.0.1:{srv.server_address[1]}/harness.html")
        for proc in bundle["procedures"]:
            js = pg.evaluate("""async ([proc, script]) => { const { LocalRunner } = await import('/offline.js'); const r = new LocalRunner(proc); const out = [];
              for (const c of script) { const b = ({start:()=>r.start(), next:()=>r.next(), repeat:()=>r.repeat(), more:()=>r.more(), back:()=>r.back(), fail:()=>r.failed(), lockout:()=>r.pending ? r.lockoutConfirmed() : r.next()})[c]();
                out.push([b.speak, b.gate ? b.gate.ref : null, !!b.ended]); } return out; }""", [proc, SCRIPT])
            assert js == server_trace(proc), proc["id"]
        b.close()
    srv.shutdown()
