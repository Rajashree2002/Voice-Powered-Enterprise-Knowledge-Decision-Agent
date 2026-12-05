"""Console API: where a supervisor approves what the helper is allowed to say.

Rules enforced here, not in the UI:
  * approval binds to a document VERSION; a new version enters review while the old keeps answering
  * approving a version supersedes the previous one atomically; retiring is immediate with no review
  * the review queue is the validator's output (finding rows), sorted by risk
  * the audit log is append-only (DB triggers) and has no write endpoint
"""
import json, re, shutil, statistics, time, uuid
from pathlib import Path
import bcrypt
from fastapi import APIRouter, Depends, File, HTTPException, Header, UploadFile, Query
from pydantic import BaseModel
from .db import DB, j, uj
from . import identifiers, ingest, procedures, figures as fg, corpus
from .gateway_auth import make_token, check_token

ROLES = {"viewer": 1, "supervisor": 2, "admin": 3}
SEV = {"reject": 0, "high": 1, "medium": 2, "low": 3}

def hash_pw(pw: str) -> str: return bcrypt.hashpw(pw.encode(), bcrypt.gensalt(12)).decode()
def check_pw(pw: str, h: str) -> bool:
    try: return bcrypt.checkpw(pw.encode(), h.encode())
    except Exception: return False

class Login(BaseModel): user_id: str; password: str
class StepsEdit(BaseModel): steps: list
class Flag(BaseModel): note: str = ""
class Reclass(BaseModel): kind: str
class PersonIn(BaseModel): name: str; role: str; work_area: str = ""; password: str | None = None; kind: str = "console"
class PersonPatch(BaseModel): role: str | None = None; work_area: str | None = None; active: bool | None = None

def language_of(texts):
    t = " ".join(texts)
    if re.search(r"[஀-௿]", t): return "Tamil"
    if re.search(r"[ऀ-ॿ]", t): return "Hindi"
    if re.search(r"\b(varudhu|panniten|innum|illa|aama|sari|vendam|enna|pannunga|irukku|nahi|hai|ho gaya|kar|karo|abhi|mein|ka)\b", t, re.I): return "Tanglish/Hinglish"
    return "English"

def make_console(db: DB, secret: str, upload_dir, out_dir, clock=time.time):
    r = APIRouter(prefix="/console/api")
    upload_dir = Path(upload_dir); upload_dir.mkdir(parents=True, exist_ok=True)
    fails: dict[str, list] = {}

    def audit(who, event, detail, pid=None):
        db.x("INSERT INTO audit(ts,session_id,worker,event,detail,procedure_id,step) VALUES(?,?,?,?,?,?,?)", clock(), "console", who, event,
             detail if isinstance(detail, str) else j(detail), pid, None)

    def need(role):
        def dep(authorization: str = Header(default="")):
            who = check_token(secret, authorization.removeprefix("Bearer ").strip()) if authorization else None
            if not who: raise HTTPException(401, "Sign in required")
            uid, rl = who
            u = db.one("SELECT * FROM app_user WHERE user_id=? AND active=1 AND kind='console'", uid)
            if not u or ROLES.get(u["role"], 0) < ROLES[role]: raise HTTPException(403, "Your role cannot do this")
            return u                                     # role is read from the DB each time, not trusted from the token
        return dep

    # ---------- auth ----------
    @r.post("/login")
    def login(b: Login):
        now = clock(); f = [t for t in fails.get(b.user_id, []) if now - t < 300]
        if len(f) >= 5: raise HTTPException(429, "Too many attempts. Try again in a few minutes.")
        u = db.one("SELECT * FROM app_user WHERE user_id=? AND active=1 AND kind='console'", b.user_id)
        if not u or not check_pw(b.password, u["pw_hash"] or ""):
            fails[b.user_id] = f + [now]; audit(b.user_id, "console_login_failed", ""); raise HTTPException(401, "That sign-in did not work.")
        fails.pop(b.user_id, None); audit(b.user_id, "console_login", "")
        return dict(token=make_token(secret, u["user_id"], u["role"], ttl=8 * 3600), name=u["name"], role=u["role"])

    @r.get("/me")
    def me(u=Depends(need("viewer"))): return dict(user_id=u["user_id"], name=u["name"], role=u["role"])

    # ---------- sessions (derived from the audit trail) ----------
    def session_rows(limit=200):
        starts = db.q("SELECT session_id, worker, ts, detail FROM audit WHERE event='session_started' ORDER BY ts DESC LIMIT ?", limit)
        out = []
        for s in starts:
            ev = db.q("SELECT event, detail, procedure_id, ts FROM audit WHERE session_id=? ORDER BY id", s["session_id"])
            utt = [e["detail"] for e in ev if e["event"] == "utterance"]
            names = [e["event"] for e in ev]
            ended = [e for e in ev if e["event"] == "procedure_ended"]
            if "submitted" in names: outcome = "work_order"
            elif any(e["detail"] == "escalate" for e in ended): outcome = "escalated"
            elif "no_source" in names: outcome = "unanswered"
            elif utt: outcome = "resolved"
            else: outcome = "idle"
            src = next((e for e in ev if e["event"] == "answer_from"), None)
            pid = next((e["procedure_id"] for e in ev if e["procedure_id"]), None)
            doc = None
            if pid:
                p = db.one("SELECT doc_id, doc_version FROM procedure WHERE id=?", pid); doc = p and f"{p['doc_id']} v{p['doc_version']}"
            elif src: doc = uj(src["detail"])["doc"]
            ms = [float(e["detail"]) for e in ev if e["event"] == "turn_ms"]
            out.append(dict(session_id=s["session_id"], worker=s["worker"], ts=s["ts"], machine=uj(s["detail"]).get("machine"),
                            language=language_of(utt), first=utt[0] if utt else "", turns=len(utt), source=doc, outcome=outcome,
                            flagged=bool(db.one("SELECT 1 x FROM review_flag WHERE session_id=?", s["session_id"])), max_ms=max(ms) if ms else None))
        return out

    @r.get("/sessions")
    def sessions(outcome: str | None = None, u=Depends(need("viewer"))):
        rows = session_rows()
        return [x for x in rows if not outcome or x["outcome"] == outcome]

    @r.get("/sessions/{sid}")
    def session_detail(sid: str, u=Depends(need("viewer"))):
        ev = db.q("SELECT ts, event, detail, procedure_id, step FROM audit WHERE session_id=? ORDER BY id", sid)
        if not ev: raise HTTPException(404)
        return dict(session_id=sid, events=ev, flags=db.q("SELECT * FROM review_flag WHERE session_id=?", sid))

    @r.post("/sessions/{sid}/flag")
    def flag(sid: str, b: Flag, u=Depends(need("supervisor"))):
        db.x("INSERT INTO review_flag(session_id,by_user,note,ts) VALUES(?,?,?,?)", sid, u["user_id"], b.note, clock())
        audit(u["user_id"], "session_flagged", dict(session=sid, note=b.note)); return {"ok": True}

    # ---------- overview ----------
    @r.get("/overview")
    def overview(u=Depends(need("viewer"))):
        rows = session_rows(2000)
        used = [x for x in rows if x["outcome"] != "idle"]
        resolved = [x for x in used if x["outcome"] == "resolved"]
        ms = [x["max_ms"] for x in used if x["max_ms"] is not None]
        pct = lambda p: (sorted(ms)[min(len(ms) - 1, int(len(ms) * p))] if ms else None)
        topics = {}
        for e in db.q("SELECT detail FROM audit WHERE event='utterance'"):
            for k, kind in identifiers.scan(e["detail"]):
                if kind in ("alarm", "part"): topics[k] = topics.get(k, 0) + 1
        unanswered = db.q("SELECT detail, COUNT(*) n FROM audit WHERE event='no_source' GROUP BY detail ORDER BY n DESC LIMIT 10")
        docs = db.q("SELECT status, COUNT(*) n FROM document GROUP BY status")
        procs = db.q("SELECT status, COUNT(*) n FROM procedure GROUP BY status")
        return dict(sessions=len(used), resolved_without_supervisor=(round(100 * len(resolved) / len(used), 1) if used else None),
                    latency_ms=dict(p50=pct(.5), p95=pct(.95)), topics=sorted(topics.items(), key=lambda kv: -kv[1])[:10],
                    unanswered=unanswered, documents={d["status"]: d["n"] for d in docs}, procedures={p["status"]: p["n"] for p in procs},
                    identifiers=db.one("SELECT COUNT(*) n FROM identifier")["n"], needs_review=(db.one("SELECT COUNT(*) n FROM procedure WHERE status='needs_review'")["n"]),
                    sample_marked=db.one("SELECT COUNT(*) n FROM document WHERE sample_marking IS NOT NULL")["n"])

    # ---------- procedures: the review queue ----------
    def proc_view(p):
        fl = db.q("SELECT severity, rule, detail FROM finding WHERE procedure_id=?", p["id"])
        fl.sort(key=lambda f: SEV.get(f["severity"], 9))
        return dict(id=p["id"], doc_id=p["doc_id"], doc_version=p["doc_version"], section_ref=p["section_ref"], title=p["title"], status=p["status"],
                    steps=uj(p["steps"]), preconditions=uj(p["preconditions"]), applies_to_codes=uj(p["applies_to_codes"]), findings=fl, risk=min([SEV.get(f["severity"], 9) for f in fl] or [9]))

    @r.get("/procedures")
    def procs(status: str = "needs_review", u=Depends(need("viewer"))):
        rows = [proc_view(p) for p in db.q("SELECT * FROM procedure WHERE status=?", status)]
        return sorted(rows, key=lambda p: (p["risk"], p["doc_id"], p["section_ref"]))     # review queue sorted by risk

    def _get_proc(pid):
        p = db.one("SELECT * FROM procedure WHERE id=?", pid)
        if not p: raise HTTPException(404)
        return p

    def _revalidate(p, steps):
        pr = dict(id=p["id"], doc_id=p["doc_id"], doc_version=p["doc_version"], section_ref=p["section_ref"], title=p["title"], steps=steps,
                  preconditions=uj(p["preconditions"]), _sec_pages=sorted({s["source"]["page"] for s in steps} | {s["source"].get("end_page", s["source"]["page"]) for s in steps}))
        # a supervisor cannot cite a page the section does not span: pages come from the original extraction
        orig = uj(p["steps"]); pr["_sec_pages"] = sorted({s["source"]["page"] for s in orig} | {s["source"].get("end_page", s["source"]["page"]) for s in orig})
        return procedures.validate(pr)

    @r.put("/procedures/{pid}/steps")
    def edit_steps(pid: str, b: StepsEdit, u=Depends(need("supervisor"))):
        p = _get_proc(pid); old = uj(p["steps"])
        fl = _revalidate(p, b.steps)
        rej = [f for f in fl if f[0] == "reject"]
        if rej: raise HTTPException(422, dict(message="Edit rejected by the validator", findings=[dict(rule=x[1], detail=x[2]) for x in rej]))
        db.x("UPDATE procedure SET steps=?, status='needs_review' WHERE id=?", j(b.steps), pid)     # an edit always returns to review
        db.x("DELETE FROM finding WHERE procedure_id=?", pid)
        for sev, rule, detail in fl: db.x("INSERT INTO finding VALUES(?,?,?,?,?)", pid, p["doc_id"], sev, rule, detail)
        audit(u["user_id"], "procedure_edited", dict(before=old, after=b.steps), pid); return proc_view(_get_proc(pid))

    @r.post("/procedures/{pid}/approve")
    def approve_proc(pid: str, u=Depends(need("supervisor"))):
        p = _get_proc(pid); fl = _revalidate(p, uj(p["steps"]))
        if any(f[0] == "reject" for f in fl): raise HTTPException(422, "The validator still rejects this procedure; edit it first.")
        db.x("UPDATE procedure SET status='approved' WHERE id=?", pid)
        audit(u["user_id"], "procedure_approved", dict(doc=p["doc_id"], version=p["doc_version"], section=p["section_ref"]), pid)
        ingest._link_identifiers(db, p["doc_id"]); return proc_view(_get_proc(pid))

    @r.post("/procedures/{pid}/reject")
    def reject_proc(pid: str, u=Depends(need("supervisor"))):
        p = _get_proc(pid); db.x("UPDATE procedure SET status='rejected' WHERE id=?", pid)
        audit(u["user_id"], "procedure_rejected", "", pid); return {"ok": True}

    # ---------- documents ----------
    @r.get("/documents")
    def documents(u=Depends(need("viewer"))):
        rows = db.q("SELECT doc_id, version, title, pages, status, sample_marking FROM document ORDER BY doc_id, version")
        for d in rows:
            d["procedures_open"] = db.one("SELECT COUNT(*) n FROM procedure WHERE doc_id=? AND doc_version=? AND status='needs_review'", d["doc_id"], d["version"])["n"]
            d["procedures"] = db.one("SELECT COUNT(*) n FROM procedure WHERE doc_id=? AND doc_version=?", d["doc_id"], d["version"])["n"]
        return rows

    @r.post("/documents")
    async def upload(file: UploadFile = File(...), u=Depends(need("admin"))):
        if not (file.filename or "").lower().endswith(".pdf"): raise HTTPException(400, "Only PDF files")
        data = await file.read()
        if not data.startswith(b"%PDF") or len(data) > 40_000_000: raise HTTPException(400, "That does not look like a PDF within the size limit")
        tmp = upload_dir / f"{uuid.uuid4().hex}.pdf"; tmp.write_bytes(data)
        try: d = corpus.load(tmp)
        except Exception: tmp.unlink(missing_ok=True); raise HTTPException(400, "The PDF could not be read")
        if db.one("SELECT 1 x FROM document WHERE doc_id=? AND version=?", d.doc_id, d.version): tmp.unlink(); raise HTTPException(409, f"{d.doc_id} version {d.version} already exists; upload a new version number")
        dest = upload_dir / f"{d.doc_id}_v{d.version}.pdf"; shutil.move(tmp, dest)
        d_dir = upload_dir / "stage" / uuid.uuid4().hex; d_dir.mkdir(parents=True); shutil.copy(dest, d_dir / dest.name)
        rep = ingest.ingest_files(db, [str(dest)], figures=True, out_dir=out_dir, status="needs_review")
        audit(u["user_id"], "document_uploaded", dict(doc=d.doc_id, version=d.version), None)
        return dict(doc_id=d.doc_id, version=d.version, status="needs_review", procedures=rep["procedures"], rejected=rep["rejected"])

    @r.post("/documents/{doc_id}/{version}/approve")
    def approve_doc(doc_id: str, version: str, acknowledge_lost: bool = False, u=Depends(need("supervisor"))):
        d = db.one("SELECT * FROM document WHERE doc_id=? AND version=?", doc_id, version)
        if not d: raise HTTPException(404)
        if d["status"] not in ("needs_review", "uploaded"): raise HTTPException(409, f"Cannot approve a document that is {d['status']}")
        open_n = db.one("SELECT COUNT(*) n FROM procedure WHERE doc_id=? AND doc_version=? AND status='needs_review'", doc_id, version)["n"]
        if open_n: raise HTTPException(409, f"{open_n} procedure(s) still need review; approve or reject them first.")
        prev = db.q("SELECT version FROM document WHERE doc_id=? AND status='approved' AND version!=?", doc_id, version)
        if prev:        # coverage guard: a version that silently drops identifiers breaks the worker's lookups
            old = {(x["key"], x["kind"]) for x in db.q("SELECT key, kind FROM identifier WHERE doc_id=? AND doc_version=? AND kind IN ('alarm','part')", doc_id, prev[0]["version"])}
            new = {(x["key"], x["kind"]) for x in db.q("SELECT key, kind FROM identifier WHERE doc_id=? AND doc_version=? AND kind IN ('alarm','part')", doc_id, version)}
            lost = sorted(k for k, _ in old - new)
            if lost and not acknowledge_lost:
                raise HTTPException(409, dict(message=f"Version {version} no longer contains {len(lost)} identifier(s) that {prev[0]['version']} answers for.", lost=lost, hint="Approve with acknowledge_lost=true if that is intended."))
        db.x("UPDATE document SET status='approved' WHERE doc_id=? AND version=?", doc_id, version)          # new version live ...
        db.x("UPDATE document SET status='superseded' WHERE doc_id=? AND status='approved' AND version!=?", doc_id, version)  # ... old one steps down
        ingest._link_identifiers(db)
        audit(u["user_id"], "document_approved", dict(doc=doc_id, version=version, superseded=[p["version"] for p in prev])); return {"ok": True, "superseded": [p["version"] for p in prev]}

    @r.post("/documents/{doc_id}/{version}/retire")
    def retire_doc(doc_id: str, version: str, u=Depends(need("admin"))):
        d = db.one("SELECT * FROM document WHERE doc_id=? AND version=?", doc_id, version)
        if not d: raise HTTPException(404)
        db.x("UPDATE document SET status='retired' WHERE doc_id=? AND version=?", doc_id, version)          # immediate: no review step
        audit(u["user_id"], "document_retired", dict(doc=doc_id, version=version)); return {"ok": True}

    @r.get("/documents/{doc_id}/{version}/figures")
    def doc_figs(doc_id: str, version: str, u=Depends(need("viewer"))):
        return db.q("SELECT id, page, kind, region_kind_auto, overridden, caption FROM figure WHERE doc_id=? AND doc_version=? AND kind!='text' ORDER BY page", doc_id, version)

    @r.post("/figures/{fid}/reclassify")
    def reclass(fid: str, b: Reclass, u=Depends(need("supervisor"))):
        if b.kind not in ("photo", "lineart", "colour_semantic", "mixed"): raise HTTPException(400, "Unknown figure kind")
        f = db.one("SELECT f.*, d.path FROM figure f JOIN document d ON d.doc_id=f.doc_id AND d.version=f.doc_version WHERE f.id=?", fid)
        if not f: raise HTTPException(404)
        fg.reclassify(db, fid, b.kind, f["path"], out_dir)
        audit(u["user_id"], "figure_reclassified", dict(figure=fid, was=f["kind"], now=b.kind)); return {"ok": True}

    # ---------- audit (read only) ----------
    @r.get("/audit")
    def audit_log(event: str | None = None, worker: str | None = None, limit: int = Query(200, le=1000), u=Depends(need("viewer"))):
        sql, a = "SELECT id, ts, session_id, worker, event, detail, procedure_id, step FROM audit WHERE 1=1", []
        if event: sql += " AND event=?"; a.append(event)
        if worker: sql += " AND worker=?"; a.append(worker)
        return db.q(sql + " ORDER BY id DESC LIMIT ?", *a, limit)

    # ---------- people ----------
    @r.get("/people")
    def people(u=Depends(need("admin"))):
        return db.q("SELECT user_id, name, role, work_area, active, kind FROM app_user ORDER BY kind, name")

    @r.post("/people")
    def add_person(b: PersonIn, u=Depends(need("admin"))):
        if b.kind == "console" and (b.role not in ROLES or not b.password or len(b.password) < 10): raise HTTPException(400, "Console users need a valid role and a password of at least 10 characters")
        if b.kind == "worker" and b.role not in ("operator", "technician"): raise HTTPException(400, "Worker role must be operator or technician")
        uid = ("C-" if b.kind == "console" else "W-") + uuid.uuid4().hex[:6].upper()
        db.x("INSERT INTO app_user(user_id,name,role,work_area,pw_hash,kind) VALUES(?,?,?,?,?,?)", uid, b.name, b.role, b.work_area, hash_pw(b.password) if b.password else None, b.kind)
        audit(u["user_id"], "person_added", dict(user=uid, role=b.role, kind=b.kind)); return dict(user_id=uid)

    @r.patch("/people/{uid}")
    def patch_person(uid: str, b: PersonPatch, u=Depends(need("admin"))):
        t = db.one("SELECT * FROM app_user WHERE user_id=?", uid)
        if not t: raise HTTPException(404)
        if uid == u["user_id"] and (b.active is False or (b.role and b.role != "admin")): raise HTTPException(400, "You cannot remove your own admin access")
        for col, v in (("role", b.role), ("work_area", b.work_area), ("active", None if b.active is None else int(b.active))):
            if v is not None: db.x(f"UPDATE app_user SET {col}=? WHERE user_id=?", v, uid)
        audit(u["user_id"], "person_changed", dict(user=uid, **b.model_dump(exclude_none=True))); return {"ok": True}

    @r.post("/people/{uid}/worker-token")
    def worker_token(uid: str, u=Depends(need("admin"))):
        t = db.one("SELECT * FROM app_user WHERE user_id=? AND kind='worker' AND active=1", uid)
        if not t: raise HTTPException(404)
        audit(u["user_id"], "worker_token_issued", dict(user=uid)); return dict(token=make_token(secret, uid, t["role"]))

    return r
