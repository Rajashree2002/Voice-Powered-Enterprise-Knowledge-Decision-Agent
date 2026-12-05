"""The full app: worker UI + voice + plant brain.   python app_server.py   then open http://127.0.0.1:8811/ui/?machine=CNC-02
 - /ui/...        the worker UI (our index.html + bridge.js; three.js, wake word etc. are read from the old build's client folder)
 - /figures/{id}  manual pages and rows the UI shows beside an answer
 - /token         one-time Gemini token (your API key never reaches the browser)
 - /turn /search /event   the plant brain (answers, manuals, taps and the on-screen Yes / Not yet)"""
import hashlib, hmac, html, http.cookies, http.server, json, mimetypes, os, pathlib, re, sys, time, urllib.parse, uuid
sys.stdout.reconfigure(encoding="utf-8", errors="replace"); sys.stderr.reconfigure(encoding="utf-8", errors="replace")   # Tamil/Hindi in log lines crashed the cp1252 console
import brain
from step5_server import SYSTEM, TOOLS, MODEL, mint

HERE = pathlib.Path(__file__).parent
UI = HERE / "ui"
WEB = HERE / "web"
OLD_CLIENT = pathlib.Path(os.environ.get("PLANT_PARENT") or (str(pathlib.Path(__file__).resolve().parent) if (pathlib.Path(__file__).resolve().parent / "plant_helper").is_dir() else r"D:\build with gemini")) / "plant_helper" / "client"   # lib/, vendor/, wake.js, voice.js, offline.js
PORT = int(os.environ.get("APP_PORT", "8811"))
TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".wasm": "application/wasm", ".onnx": "application/octet-stream",
         ".html": "text/html; charset=utf-8", ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png"}

# Backchannels: sounds and words that only acknowledge. They are never a question, never a command, and must never start or confirm anything.
# (yes / yeah / sure / haan / aama / sari are NOT here: those are answers to an offer or a gate, handled by the brain.)
_FILLER_WORDS = (r"m+h*m+|h+m+|m+|u+h+|u+m+|e+r+m*|a+h+|a+h+a+n*|o+h+|o+h+o+|o+o+h+|a+c+h+a+|a+c+h+h+a+|ha+n+ji|uh[ -]?huh|mm[ -]?hm+|ok|okay|ok+ay|alright|all right|right|fine|cool|nice|great|good|"
                 r"wow|well|so|then|like that|like this|that's it|thats it|i see|got it|understood|i got it|okay then|ok then|alright then|oh okay|ah okay|ok ok|okay okay|theek hai|thik hai|bro|dude|"
                 r"ம்+|ம்ம்+|ஆஹா|அப்படியா|ஓ|ஓகே|ஐயோ|हम्?म+|हूँ|हम|अच्छा|अछा|ओह|ओहो|ठीक है|ओके|ऐसे ही")
_FILLER = re.compile(r"(?:(?:" + _FILLER_WORDS + r")[\s.,!?…\-]*)+", re.I)
def is_filler(t: str) -> bool:
    t = (t or "").strip().lower()
    return bool(t) and len(t) <= 40 and bool(_FILLER.fullmatch(t))

def safe(root: pathlib.Path, rel: str):
    f = (root / rel).resolve()
    return f if (root.resolve() in f.parents or f == root.resolve()) and f.is_file() else None

# Access code for the public (Cloudflare tunnel) address. Requests that come through Cloudflare carry Cf-Connecting-IP;
# those must show the code once (kept as a cookie for 30 days). Local requests on this PC are not asked.
# Set MANU_ACCESS_CODE in .env to turn it on; leave it empty to turn it off.
def _access_code(): return os.environ.get("MANU_ACCESS_CODE", "").strip()
def _access_token(code): return hashlib.sha256(("manu-access:" + code).encode()).hexdigest()
ACCESS_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Manu — your manufacturing assistant</title>
<style>body{margin:0;min-height:100dvh;display:grid;place-items:center;background:#070B08;color:#E7F0E2;font-family:Quicksand,system-ui,sans-serif}
form{width:min(340px,86vw);display:flex;flex-direction:column;gap:12px}h1{margin:0 0 6px;font-size:26px;font-weight:500}
p{margin:0 0 8px;color:#92A68C;font-size:14.5px;line-height:1.5}label{font-size:13px;color:#92A68C}
input{font:inherit;font-size:16px;padding:12px 16px;border-radius:999px;border:1px solid rgba(143,190,126,.3);background:#0D140F;color:#E7F0E2}
button{font:inherit;font-weight:600;font-size:15px;min-height:46px;border-radius:999px;border:0;background:#8FBE7E;color:#0B110D;cursor:pointer}
.err{color:#F0A08A;font-size:13.5px}</style></head><body>
<form method="post" action="/access"><h1>Manu</h1><p>Enter the access code you were given to open your manufacturing assistant.</p>
<label for="code">Access code</label><input id="code" name="code" type="password" autocomplete="current-password" required autofocus>
<input type="hidden" name="next" value="{next}">{err}<button>Open Manu</button></form></body></html>"""

class H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _send(self, code, body: bytes, ctype="application/octet-stream", extra=None):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def _json(self, body, code=200): self._send(code, json.dumps(body, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def _allowed(self):
        code = _access_code()
        if not code or not self.headers.get("Cf-Connecting-IP"): return True
        ck = http.cookies.SimpleCookie()
        try: ck.load(self.headers.get("Cookie") or "")
        except Exception: return False
        return "manu_access" in ck and hmac.compare_digest(ck["manu_access"].value, _access_token(code))
    def _access_page(self, nxt="/", err="", code=200):
        nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
        body = ACCESS_PAGE.replace("{next}", html.escape(nxt, quote=True)).replace("{err}", f'<div class="err" role="alert">{err}</div>' if err else "")
        self._send(code, body.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
    def _access_post(self):
        n = int(self.headers.get("Content-Length") or 0); form = urllib.parse.parse_qs(self.rfile.read(n).decode("utf-8", "replace"))
        got, nxt, code = (form.get("code") or [""])[0].strip(), (form.get("next") or ["/"])[0], _access_code()
        if code and hmac.compare_digest(got.encode(), code.encode()):
            nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
            return self._send(303, b"", extra={"Location": nxt, "Set-Cookie": f"manu_access={_access_token(code)}; Path=/; Max-Age=2592000; HttpOnly; Secure; SameSite=Lax"})
        time.sleep(1.0)                                            # slows guessing
        self._access_page(nxt, "That code is not right. Check it and try again.", 401)

    def do_GET(self):
        p = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
        if p == "/access": return self._access_page(urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("next", ["/"])[0])
        if not self._allowed():
            if p in ("/", "", "/ui") or p.startswith("/ui/") and p.endswith(("/", ".html")):
                return self._send(302, b"", extra={"Location": "/access?next=" + urllib.parse.quote(self.path, safe="")})
            return self._send(401, b"access code required", "text/plain")
        if p in ("/", ""): return self._send(302, b"", extra={"Location": "/ui/?" + (urllib.parse.urlparse(self.path).query or "machine=CNC-02")})
        if p.startswith("/figures/"): return self.figure(p.split("/")[2])
        if p.startswith("/page/"):
            try:
                _, _, doc, n = p.split("/"); png = brain._page_png(doc, int(n), urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("mark", [""])[0])
                return self._send(200, png.read_bytes(), "image/png")
            except Exception as e: return self._send(404, str(e).encode(), "text/plain")
        if p == "/health": return self._json({"ok": True})
        f = None
        if p == "/ui": return self._send(302, b"", extra={"Location": "/ui/"})
        if p.startswith("/ui/"):
            rel = p[4:] or "index.html"
            if rel.endswith("/"): rel += "index.html"
            f = safe(UI, rel) or safe(OLD_CLIENT, rel)
        else:
            f = safe(WEB, p.lstrip("/"))
        if not f: return self._send(404, b"not found", "text/plain")
        ctype = TYPES.get(f.suffix.lower()) or mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        self._send(200, f.read_bytes(), ctype, {"Cache-Control": "no-store"})

    def figure(self, fid):
        db, _ = brain._shared()
        r = db.one("SELECT * FROM figure WHERE id=?", fid)
        if not r: return self._send(404, b"no such figure", "text/plain")
        if r["asset_svg"]: return self._send(200, r["asset_svg"].encode("utf-8") if isinstance(r["asset_svg"], str) else r["asset_svg"], "image/svg+xml")
        png = r["asset_png"] and pathlib.Path(r["asset_png"])
        if png and png.exists(): return self._send(200, png.read_bytes(), "image/png")
        if r["content"]: return self._json({"kind": "text", "rows": json.loads(r["content"]), "caption": r["caption"]})
        self._send(404, b"no asset", "text/plain")

    def do_POST(self):
        if self.path == "/access": return self._access_post()
        if not self._allowed(): return self._json({"error": "access code required"}, 401)
        try:
            n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
            sid, machine = str(body.get("sid", "")), str(body.get("machine") or "CNC-02")
            if self.path == "/token":
                sid = sid or uuid.uuid4().hex
                hint = brain.state_hint(sid)                       # the brain's state outlives a voice session: tell the new one
                system = SYSTEM + ("\n" + hint if hint else "")
                return self._json({"token": mint(system), "model": MODEL, "systemInstruction": system, "tools": TOOLS, "sid": sid})
            if self.path == "/search":                             # read-only retry search by the model
                q = str(body.get("query", "")).strip()
                ps = brain.passages(q) if q else []; parts = brain.parts_for(q) if q else []
                if q and brain._LOW_STOCK.search(q):               # whole-inventory question: every part below minimum
                    parts = [f"{r['part']} {r['description']}: {r['on_hand']} on hand, minimum {r['min_stock']}, lead time {r['lead_time']}, bin {r['bin']}" for r in brain.low_stock()] or ["Every spare part is at or above its minimum stock."]
                code = brain._code_in(q)
                history = brain.history_lines(brain.past_fixes(code, machine)) if code else []      # past work orders as a second source
                print(f"[search] {q!r} -> {[(p['doc'], p['page']) for p in ps]}" + (f" parts={len(parts)}" if parts else "") + (f" history={code}" if history else ""))
                return self._json({"passages": ps, "parts": parts, "history": history})
            if self.path == "/show":                               # on-demand display of manual tables / figures / pages (read-only)
                r = brain.show(str(body.get("query", "")), str(body.get("want", "")) or "auto", sid)
                if sid:
                    try: _s = brain.session(sid, machine=machine); _s.gate.audit(_s.sid, _s.worker, "show_manual", dict(query=str(body.get("query", ""))[:120], shown=[i["title"] for i in r["items"]]))
                    except Exception: pass
                print(f"[show] {body.get('query')!r} -> {[(i['kind'], i['title']) for i in r['items']]}")
                return self._json(r)
            if self.path == "/turn":
                text = str(body.get("text", "")).strip()
                if not sid or not text: return self._json({"error": "sid and text required"}, 400)
                if not str(body.get("heard", "")).strip():         # no transcript of new worker speech: a phantom tool call never reaches the brain
                    print(f"[{sid[:6]}] IGNORED call with no worker speech: {text!r}")
                    return self._json(dict(say="", verbatim=True, in_progress=True, ignored=True, step=None, confirm=None, notes=[], passages=[], parts=[], events=[], ui_events=[]))
                english = str(body.get("english", "")).strip() or text
                if is_filler(english) or is_filler(text):
                    print(f"[{sid[:6]}] IGNORED filler: {text!r}")          # a backchannel ("mhm", "okay") is not a question and never starts an offer
                    s0 = brain._sessions.get(sid); busy = bool(s0 and ((s0.runner and not s0.runner.ended) or s0.pending_token or s0.offered_procedure or getattr(s0, "offered_wo", None)))
                    return self._json(dict(say="", verbatim=True, in_progress=busy, ignored=True, step=None, confirm=None, notes=[], passages=[], parts=[], events=[], ui_events=[]))
                r = brain.turn(sid, english, machine=machine)
                print(f"[{sid[:6]}] worker: {text!r}" + (f"  (english: {english!r})" if english != text else "") +
                      (f"\n         passages: {[(p['doc'], p['page']) for p in r['passages']]}" if r["passages"] else f"\n         say({'EXACT' if r['verbatim'] else 'free'}): {r['say']}"))
                return self._json(r)
            if self.path == "/metrics":                            # one record per voice session (latency, language, outcomes, tokens), updated as it goes
                import metrics
                metrics.save(brain._shared()[0], body)
                return self._json({"ok": True})
            if self.path == "/event":                              # wake / tap / barge_in / ui_confirm / ui_decline
                kind = str(body.get("type", ""))
                r = brain.event(sid, kind, body.get("draft_token"), machine=machine)
                print(f"[{sid[:6]}] event {kind}" + (f" -> {r['say']!r}" if r["say"] else ""))
                return self._json(r)
            self._send(404, b"not found", "text/plain")
        except Exception as e:
            print("error:", repr(e)); self._json({"error": str(e)[:300]}, 500)
    def log_message(self, *a): pass

if __name__ == "__main__":
    print(f"model {MODEL}\nworker UI   http://127.0.0.1:{PORT}/ui/?machine=CNC-02   (add &nowake to skip the wake word)\nplain test  http://127.0.0.1:{PORT}/voice.html\nCtrl+C to stop")
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
