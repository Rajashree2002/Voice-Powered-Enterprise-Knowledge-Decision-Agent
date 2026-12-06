"""The supervisor console, live.   python console_server.py   then open http://127.0.0.1:8812/console/
Same database as the worker app (plant_data/plant.db). Adds /console/api/live: a Server-Sent Events stream that pushes every audit
row the moment the worker app writes it (async, no polling from the browser)."""
import asyncio, json, os, pathlib, secrets, sys
HERE = pathlib.Path(__file__).parent
PARENT = os.environ.get("PLANT_PARENT") or (str(pathlib.Path(__file__).resolve().parent) if (pathlib.Path(__file__).resolve().parent / "plant_helper").is_dir() else r"D:\build with gemini")
if PARENT not in sys.path: sys.path.insert(0, PARENT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
from common import load_env
load_env()
import uvicorn
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from plant_helper.db import DB
from plant_helper.console import make_console, hash_pw
from plant_helper.gateway_auth import check_token

PORT = int(os.environ.get("CONSOLE_PORT", "8812"))

def env_set(key: str, value: str):
    """Persist a generated secret in .env (never printed)."""
    f = HERE / ".env"; lines = f.read_text(encoding="utf-8").splitlines() if f.exists() else []
    if not any(l.startswith(key + "=") for l in lines): f.open("a", encoding="utf-8").write(("\n" if lines and not lines[-1] == "" else "") + f"{key}={value}\n")
    os.environ[key] = value

if not os.environ.get("PLANT_SECRET"): env_set("PLANT_SECRET", secrets.token_hex(32))
SECRET = os.environ["PLANT_SECRET"]
db = DB(HERE / "plant_data" / "plant.db")
created = False
if not db.one("SELECT 1 x FROM app_user WHERE user_id='admin'"):       # first run (or after a rebuild): make the admin sign-in
    pw = os.environ.get("CONSOLE_ADMIN_PASSWORD") or secrets.token_urlsafe(12)
    if not os.environ.get("CONSOLE_ADMIN_PASSWORD"): env_set("CONSOLE_ADMIN_PASSWORD", pw)
    db.x("INSERT INTO app_user(user_id,name,role,pw_hash,kind) VALUES('admin','Administrator','admin',?,'console')", hash_pw(pw)); created = True

app = FastAPI(title="Manu console")
app.include_router(make_console(db, SECRET, HERE / "plant_data" / "uploads", HERE / "plant_data" / "figures"))

@app.get("/console/api/live")
async def live(request: Request, token: str = Query("")):
    who = check_token(SECRET, token) if token else None
    u = who and db.one("SELECT * FROM app_user WHERE user_id=? AND active=1 AND kind='console'", who[0])
    if not u: raise HTTPException(401, "Sign in required")
    last = db.one("SELECT COALESCE(MAX(id),0) m FROM audit")["m"]
    recent = list(reversed(db.q("SELECT id, ts, session_id, worker, event, detail, procedure_id, step FROM audit WHERE event!='turn_ms' ORDER BY id DESC LIMIT 40")))
    async def stream():
        nonlocal last
        yield "retry: 2000\n\n" + f"event: hello\ndata: {json.dumps(recent, ensure_ascii=False)}\n\n"
        idle = 0
        while True:
            if await request.is_disconnected(): return
            rows = db.q("SELECT id, ts, session_id, worker, event, detail, procedure_id, step FROM audit WHERE id>? ORDER BY id LIMIT 200", last)
            if rows:
                last = rows[-1]["id"]; idle = 0
                yield f"event: audit\ndata: {json.dumps(rows, ensure_ascii=False)}\n\n"
            else:
                idle += 1
                if idle % 20 == 0: yield ": keep-alive\n\n"
            await asyncio.sleep(0.5)
    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

@app.get("/console/api/live/since")
def live_since(after: int = 0, token: str = Query("")):
    who = check_token(SECRET, token) if token else None
    u = who and db.one("SELECT * FROM app_user WHERE user_id=? AND active=1 AND kind='console'", who[0])
    if not u: raise HTTPException(401, "Sign in required")
    return db.q("SELECT id, ts, session_id, worker, event, detail, procedure_id, step FROM audit WHERE id>? ORDER BY id LIMIT 200", after)

# ---- pilot metrics and spoken fix notes (admin review) ----
import metrics, brain
from fastapi import Body
from fastapi.responses import Response

def _who(token: str, need: str = "viewer"):
    who = check_token(SECRET, token) if token else None
    u = who and db.one("SELECT * FROM app_user WHERE user_id=? AND active=1 AND kind='console'", who[0])
    if not u: raise HTTPException(401, "Sign in required")
    if need == "admin" and u["role"] != "admin": raise HTTPException(403, "Admin only")
    return u

def _bearer(request: Request, token: str = "") -> str:
    h = request.headers.get("Authorization", ""); return h[7:] if h.startswith("Bearer ") else token

@app.get("/console/api/metrics")
def metrics_summary(request: Request, token: str = Query(""), days: int = 0):
    _who(_bearer(request, token))
    import time
    return metrics.summary(db, time.time() - days * 86400 if days else 0.0)

@app.get("/console/api/metrics/export")
def metrics_export(request: Request, token: str = Query(""), format: str = "csv", days: int = 0):
    _who(_bearer(request, token))
    import time
    since = time.time() - days * 86400 if days else 0.0
    if format == "json": return Response(json.dumps(metrics.export_json(db, since), ensure_ascii=False, indent=1), media_type="application/json",
                                         headers={"Content-Disposition": "attachment; filename=manu-metrics.json"})
    return Response("﻿" + metrics.export_csv(db, since), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": "attachment; filename=manu-metrics.csv"})

@app.get("/console/api/fixnotes")
def fixnotes(request: Request, token: str = Query(""), status: str = ""):
    _who(_bearer(request, token))
    brain._fix_table(db)
    q = "SELECT id, created, worker, machine, fault, fix, parts, spoken, status, reviewer, reviewed, review_note FROM fix_note"
    return db.q(q + (" WHERE status=?" if status else "") + " ORDER BY created DESC LIMIT 200", *([status] if status else []))

@app.post("/console/api/fixnotes/{note_id}")
def review_fixnote(note_id: str, request: Request, token: str = Query(""), body: dict = Body(...)):
    u = _who(_bearer(request, token), "admin")
    action = body.get("action")
    if action not in ("approve", "reject"): raise HTTPException(400, "action must be approve or reject")
    brain._fix_table(db)
    n = db.one("SELECT * FROM fix_note WHERE id=?", note_id)
    if not n: raise HTTPException(404, "No such fix note")
    if n["status"] != "pending": raise HTTPException(409, "Already " + n["status"])
    import time
    new = "approved" if action == "approve" else "rejected"
    fix = str(body.get("fix") or n["fix"]).strip()[:600]                       # the admin may tidy the wording before approving
    db.x("UPDATE fix_note SET status=?, reviewer=?, reviewed=?, review_note=?, fix=? WHERE id=?", new, u["user_id"], time.time(), str(body.get("note") or "")[:300], fix, note_id)
    db.x("INSERT INTO audit(ts,session_id,worker,event,detail,procedure_id,step) VALUES(?,?,?,?,?,?,?)",
         time.time(), n["session_id"] or "", u["user_id"], "fix_note_" + new, json.dumps(dict(id=note_id, fault=n["fault"], machine=n["machine"])), None, None)
    return {"id": note_id, "status": new}

@app.get("/")
def root(): return RedirectResponse("/console/")
app.mount("/console", StaticFiles(directory=str(HERE / "console_ui"), html=True), name="console")

if __name__ == "__main__":
    print(f"Console   http://127.0.0.1:{PORT}/console/   sign in as admin" + ("  (password saved in .env as CONSOLE_ADMIN_PASSWORD)" if created else "  (password: CONSOLE_ADMIN_PASSWORD in .env)"))
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
