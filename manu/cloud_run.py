"""Cloud Run entry point: one container, one port.
The worker app (app_server, plain http.server) runs inside on 127.0.0.1:8811. The console (FastAPI) listens on $PORT and
forwards every path outside /console to the worker app. Both share plant_data/plant.db, as they do on a PC.
Every visitor here is public, so the forwarder marks requests the way Cloudflare does: the access code (MANU_ACCESS_CODE)
then applies to the worker app, exactly as on the tunnel."""
import asyncio, http.client, http.server, os, threading
import uvicorn
from fastapi import Request
from fastapi.responses import Response

APP_PORT = 8811
os.environ["APP_PORT"] = str(APP_PORT)
import app_server                                   # loads the brain and the Gemini settings
import console_server                               # the console app, its admin sign-in and the fix-note / metrics routes

threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", APP_PORT), app_server.H).serve_forever, daemon=True).start()

app = console_server.app
app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/"]   # "/" belongs to the worker app here
_HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding", "te", "upgrade", "proxy-authorization", "accept-encoding"}

@app.api_route("/{path:path}", methods=["GET", "POST", "HEAD"], include_in_schema=False)
async def worker_app(path: str, request: Request):
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP}
    ip = (request.headers.get("x-forwarded-for") or (request.client.host if request.client else "")).split(",")[0].strip()
    headers["Cf-Connecting-IP"] = ip or "unknown"   # public visitor: the worker app asks for the access code
    body, url = await request.body(), "/" + path + (("?" + request.url.query) if request.url.query else "")
    def call():                                     # plain http.client: no redirect following, no extra dependency
        c = http.client.HTTPConnection("127.0.0.1", APP_PORT, timeout=120)
        try:
            c.request(request.method, url, body=body or None, headers=headers); r = c.getresponse()
            return r.status, r.getheaders(), r.read()
        finally: c.close()
    status, hdrs, data = await asyncio.to_thread(call)
    out = Response(data, status_code=status)
    for k, v in hdrs:
        if k.lower() not in _HOP and k.lower() != "content-encoding": out.headers.append(k, v)
    return out

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    print(f"Manu on port {port}: worker app at /ui/, console at /console/")
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", proxy_headers=True, forwarded_allow_ips="*")
