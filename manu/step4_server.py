"""Step 4: serve the browser voice page and mint one-time Gemini tokens (your real key never reaches the browser).
   python step4_server.py   then open http://127.0.0.1:8810/   (use headphones)"""
import datetime as dt, http.server, json, os, pathlib
from common import client, load_env

load_env()
MODEL = os.environ.get("LIVE_MODEL") or "gemini-3.8-live"
API = os.environ.get("PLANT_TOKEN_API") or "v1alpha"          # ephemeral tokens live on v1alpha
WEB = pathlib.Path(__file__).with_name("web")
PORT = 8810

def mint():
    from google import genai
    from google.genai import types
    c = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(api_version=API))
    now = dt.datetime.now(tz=dt.timezone.utc)
    cfg = dict(uses=1,
               expire_time=now + dt.timedelta(minutes=10),
               new_session_expire_time=now + dt.timedelta(minutes=1))
    try:    # lock the token to our model + audio output
        cfg["live_connect_constraints"] = types.LiveConnectConstraints(model=MODEL, config=types.LiveConnectConfig(response_modalities=["AUDIO"]))
        t = c.auth_tokens.create(config=cfg)
    except Exception as e:
        print("constrained token failed, retrying without constraints:", str(e)[:150])
        cfg.pop("live_connect_constraints"); t = c.auth_tokens.create(config=cfg)
    return t.name

class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=str(WEB), **k)
    def do_POST(self):
        if self.path != "/token": return self.send_error(404)
        try: body, code = {"token": mint(), "model": MODEL}, 200
        except Exception as e: body, code = {"error": str(e)[:300]}, 500; print("token error:", e)
        data = json.dumps(body).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def log_message(self, *a): pass

if __name__ == "__main__":
    print(f"model {MODEL}\nopen  http://127.0.0.1:{PORT}/   (Ctrl+C to stop)")
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
