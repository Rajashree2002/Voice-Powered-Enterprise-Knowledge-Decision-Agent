"""Offline support, server half.

GET  /offline/bundle  worker token. The approved procedures a phone should hold: the 50 most asked-about, plus the
                      alarm-code map and figure URLs. `version` is a hash of the content: it changes the moment a
                      procedure is edited, superseded or retired, and the client replaces (never merges) its copy.
POST /offline/sync    worker token. Work orders and lockout confirmations made offline. Idempotent on the client's token.
                      The worker identity comes from the token, never from the body. Everything is audited as an
                      *offline* confirmation, with the client's own timestamp beside the server's.
"""
import hashlib, json, re, time
from fastapi import APIRouter, HTTPException, Request
from .db import DB, j, uj
from .gate import Gate
from .gateway_auth import check_token
from .ingest import ACTIVE_PROC

TOP_N = 50
TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,80}$")
PRIORITIES = ("low", "medium", "high", "critical")


def make_offline(db: DB, secret: str, clock=time.time) -> APIRouter:
    r = APIRouter(prefix="/offline")
    gate = Gate(db, clock)

    def worker_of(req: Request):
        h = req.headers.get("authorization", "")
        who = check_token(secret, h.removeprefix("Bearer ").strip()) if h else None
        if not who or who[1] not in ("operator", "technician"): raise HTTPException(401, "worker token required")
        return who[0]

    @r.get("/bundle")
    def bundle(req: Request):
        worker_of(req)
        asked = {x["procedure_id"]: x["c"] for x in db.q("SELECT procedure_id, COUNT(*) c FROM audit WHERE event='procedure_started' AND procedure_id IS NOT NULL GROUP BY procedure_id")}
        procs = sorted(db.q(ACTIVE_PROC), key=lambda p: (-asked.get(p["id"], 0), p["id"]))[:TOP_N]
        out, codes, figs = [], {}, set()
        for p in procs:
            steps = uj(p["steps"])
            for s in steps:
                if s.get("figure_id"): figs.add(s["figure_id"])
            out.append(dict(id=p["id"], title=p["title"], doc_id=p["doc_id"], doc_version=p["doc_version"], section_ref=p["section_ref"],
                            applies_to_models=uj(p["applies_to_models"]), applies_to_codes=uj(p["applies_to_codes"]),
                            preconditions=uj(p["preconditions"]), steps=steps, on_success=p["on_success"], on_failure=p["on_failure"]))
            for c in uj(p["applies_to_codes"]) or []: codes.setdefault(c.upper(), []).append(p["id"])
        figs = [f for f in figs if db.one("SELECT 1 FROM figure WHERE id=?", f)]
        body = dict(procedures=out, codes=codes, figures=sorted(figs))
        version = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
        return dict(version=version, generated=clock(), **body)

    @r.post("/sync")
    async def sync(req: Request):
        worker = worker_of(req)
        try: items = (await req.json()).get("items", [])
        except Exception: raise HTTPException(400, "bad body")
        if not isinstance(items, list) or len(items) > 100: raise HTTPException(400, "bad items")
        results = []
        for it in items:
            tok = str((it or {}).get("token", "")); kind = (it or {}).get("kind"); f = (it or {}).get("fields") or {}
            at = it.get("confirmed_at") if isinstance(it.get("confirmed_at"), (int, float)) else None
            if not TOKEN.match(tok) or kind not in ("work_order", "loto"):
                results.append(dict(token=tok[:20], ok=False, reason="bad_item")); continue
            if kind == "work_order":
                if not (isinstance(f.get("machine"), str) and isinstance(f.get("fault"), str) and f.get("priority") in PRIORITIES and f["fault"].strip()):
                    results.append(dict(token=tok, ok=False, reason="bad_fields")); continue
                f = dict(machine=f["machine"][:40], fault=f["fault"][:300], priority=f["priority"])
            prior = db.one("SELECT * FROM draft WHERE token=?", tok)
            if prior:
                if prior["worker"] != worker:                       # someone else's token: never reveal, never reuse
                    results.append(dict(token=tok, ok=False, reason="token_in_use")); continue
                wo = db.one("SELECT order_id FROM work_order WHERE draft_token=?", tok)
                results.append(dict(token=tok, ok=True, status="already_submitted", order_id=wo and wo["order_id"])); continue
            db.x("INSERT INTO draft VALUES(?,?,?,?,?,?,?,?,?)", tok, f"offline-{worker}", worker, kind, j(f), "[confirmed on device, offline]", "submitted", clock(), None)
            if kind == "loto":
                gate.audit(f"offline-{worker}", worker, "lockout_confirmed_offline", dict(token=tok, client_time=at, received=clock(), fields=f))
                results.append(dict(token=tok, ok=True, status="recorded")); continue
            oid = gate._submit(db.one("SELECT * FROM draft WHERE token=?", tok), f)
            gate.audit(f"offline-{worker}", worker, "submitted_offline", dict(token=tok, order_id=oid, client_time=at, received=clock(), via="offline_confirmation"))
            results.append(dict(token=tok, ok=True, status="submitted", order_id=oid))
        return dict(results=results)

    return r
