"""Console: auth, RBAC, review queue, version lifecycle, append-only audit."""
import json, pymupdf, pytest, sqlite3
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from plant_helper import gateway, console
from plant_helper.db import uj
from plant_helper.session import Session

SECRET = "console-test-secret-long-enough"
PW = "correct horse battery"

@pytest.fixture()
def app(fresh_db, tmp_path):
    for uid, role in (("admin", "admin"), ("sue", "supervisor"), ("vic", "viewer")):
        fresh_db.x("INSERT INTO app_user(user_id,name,role,pw_hash,kind) VALUES(?,?,?,?, 'console')", uid, uid.title(), role, console.hash_pw(PW))
    fresh_db.x("INSERT INTO app_user(user_id,name,role,kind) VALUES('W-1','Raju','technician','worker')")
    a = gateway.create_app(fresh_db, secret=SECRET, pace=0, data_dir=tmp_path)
    a.state = dict(db=fresh_db); return a

@pytest.fixture()
def c(app): return TestClient(app)
def DB(app): return app.state["db"]

def tok(c, user="admin", pw=PW):
    r = c.post("/console/api/login", json=dict(user_id=user, password=pw)); assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["token"]}

def run_sessions(db):
    s = Session(db, worker="W-1", machine="CNC-02")
    s.utterance("CNC 2-la E-204 varudhu"); s.utterance("yes"); s.utterance("next")
    s2 = Session(db, worker="W-1", machine="CNC-02"); s2.utterance("what is the best pizza topping")
    s3 = Session(db, worker="W-1", machine="CNC-02"); s3.utterance("raise a work order for E-204"); s3.utterance("yes")
    return s, s2, s3

# ---------- auth ----------
def test_login_and_bad_password_and_lockout(c):
    assert c.post("/console/api/login", json=dict(user_id="sue", password="nope")).status_code == 401
    for _ in range(5): c.post("/console/api/login", json=dict(user_id="vic", password="x"))
    assert c.post("/console/api/login", json=dict(user_id="vic", password=PW)).status_code == 429
    assert c.get("/console/api/overview").status_code == 401

def test_role_is_read_from_db_not_token(c, app):
    h = tok(c, "sue"); assert c.get("/console/api/me", headers=h).json()["role"] == "supervisor"
    DB(app).x("UPDATE app_user SET role='viewer' WHERE user_id='sue'")
    assert c.post("/console/api/procedures/x/reject", headers=h).status_code == 403          # demotion bites immediately
    DB(app).x("UPDATE app_user SET active=0 WHERE user_id='sue'")
    assert c.get("/console/api/me", headers=h).status_code == 403

def test_rbac_matrix(c):
    v, s, a = tok(c, "vic"), tok(c, "sue"), tok(c, "admin")
    assert c.get("/console/api/overview", headers=v).status_code == 200
    assert c.get("/console/api/people", headers=v).status_code == 403 and c.get("/console/api/people", headers=s).status_code == 403
    assert c.post("/console/api/sessions/x/flag", json={}, headers=v).status_code == 403
    assert c.post("/console/api/documents/MAN-CNC-002/3.0/retire", headers=s).status_code == 403     # supervisors approve; admins retire
    assert c.get("/console/api/people", headers=a).status_code == 200

def test_worker_and_console_tokens_not_interchangeable(c, app):
    wt = gateway.make_token(SECRET, "W-1", "technician")
    with pytest.raises(Exception): c.get("/console/api/me", headers={"Authorization": "Bearer " + wt}).raise_for_status()
    ct = gateway.make_token(SECRET, "admin", "admin")
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/voice/live") as ws:
            ws.send_text(json.dumps(dict(type="auth", token=ct))); ws.receive_text()
    assert e.value.code == 4403

# ---------- audit ----------
def test_audit_is_append_only(c, app):
    db = DB(app); run_sessions(db)
    with pytest.raises(sqlite3.DatabaseError): db.x("UPDATE audit SET detail='x'")
    with pytest.raises(sqlite3.DatabaseError): db.x("DELETE FROM audit")
    h = tok(c, "admin")
    assert c.post("/console/api/audit", json={}, headers=h).status_code == 405 and c.delete("/console/api/audit", headers=h).status_code == 405
    rows = c.get("/console/api/audit?event=submitted", headers=h).json()
    assert rows and "consent_text" in rows[0]["detail"]

# ---------- overview / sessions ----------
def test_overview_leads_with_resolution_and_lists_unanswered(c, app):
    run_sessions(DB(app)); h = tok(c, "vic"); o = c.get("/console/api/overview", headers=h).json()
    assert o["sessions"] == 3 and o["resolved_without_supervisor"] == 33.3        # 1 resolved, 1 unanswered, 1 work order
    assert any("pizza" in u["detail"] for u in o["unanswered"]) and ("E-204", 2) in [tuple(t) for t in o["topics"]]
    assert o["latency_ms"]["p50"] is not None and o["documents"]["approved"] == 11 and o["sample_marked"] == 11

def test_sessions_outcomes_language_and_flag(c, app):
    run_sessions(DB(app)); h = tok(c, "sue")
    rows = c.get("/console/api/sessions", headers=h).json()
    assert {r["outcome"] for r in rows} == {"resolved", "unanswered", "work_order"}
    first = next(r for r in rows if r["outcome"] == "resolved"); assert first["language"] == "Tanglish/Hinglish" and first["source"].startswith("MAN-CNC-002 v3.0")
    assert c.post(f"/console/api/sessions/{first['session_id']}/flag", json=dict(note="check step 2"), headers=h).status_code == 200
    assert c.get("/console/api/sessions", headers=h).json()[0]["flagged"] or any(r["flagged"] for r in c.get("/console/api/sessions", headers=h).json())

# ---------- review queue ----------
def test_review_queue_sorted_by_risk_and_edit_returns_to_review(c, app):
    db = DB(app); h = tok(c, "sue")
    q = c.get("/console/api/procedures", headers=h).json()
    assert q == [] or q[0]["risk"] <= q[-1]["risk"]
    pid = db.one("SELECT id FROM procedure WHERE doc_id='MAN-CNC-002' AND section_ref='5.2'")["id"]
    steps = uj(db.one("SELECT steps FROM procedure WHERE id=?", pid)["steps"])
    bad = json.loads(json.dumps(steps)); bad[0]["on_fail"] = {"goto": 99}
    r = c.put(f"/console/api/procedures/{pid}/steps", json=dict(steps=bad), headers=h)
    assert r.status_code == 422 and "dangling_goto" in json.dumps(r.json())
    good = json.loads(json.dumps(steps)); good[1]["speak_as"] = "Check the cutting data."
    assert c.put(f"/console/api/procedures/{pid}/steps", json=dict(steps=good), headers=h).json()["status"] == "needs_review"
    s = Session(db, machine="CNC-02", role="technician"); s.utterance("E-204"); s.utterance("yes")
    assert s.runner.p["id"] != pid                                                                # edited procedure is out of service until re-approved
    assert c.post(f"/console/api/procedures/{pid}/approve", headers=h).json()["status"] == "approved"
    assert "walk you through" in " ".join(p["text"] for n, p in Session(db, machine="CNC-02").utterance("E-204").events if n == "caption")

# ---------- version lifecycle ----------
def make_v31(path):
    doc = pymupdf.open(); pg = doc.new_page()
    pg.insert_text((51, 812), "MAN-CNC-002 | VMC-650 (CNC 2) Operation and Troubleshooting Manual | SAMPLE / SYNTHETIC DATA for demo use", fontsize=8, fontname="helv")
    pg.insert_text((57, 40), "VMC-650 (CNC 2) Operation and Troubleshooting Manual", fontsize=14, fontname="hebo")
    pg.insert_text((57, 60), "Document ID: MAN-CNC-002  |  Version: 3.1  |  Effective: 01-Jun-2026", fontsize=9, fontname="helv")
    pg.insert_text((57, 90), "5. Spindle Fault E-204: Spindle Overload / Over-temperature", fontsize=10.5, fontname="hebo")
    pg.insert_text((57, 110), "5.2 Diagnostic steps (maintenance technician)", fontsize=10.5, fontname="hebo")
    y = 130
    for n, t in enumerate(["Read the alarm detail on the diagnostics page and note the sub-code.",
                           "Check the chiller set-point is 20 C and the oil level is above MIN.",
                           "Run the spindle without a tool for 5 minutes and watch the load meter."], 1):
        pg.insert_text((60, y), f"{n}. {t}", fontsize=10, fontname="helv"); y += 20
    doc.save(path)

def get_text(o): return " ".join(p["text"] for n, p in o.events if n == "caption" and p["whose"] == "agent")

def test_new_version_enters_review_while_old_keeps_answering(c, app, tmp_path):
    db = DB(app); a, s = tok(c, "admin"), tok(c, "sue"); pdf = tmp_path / "v31.pdf"; make_v31(pdf)
    r = c.post("/console/api/documents", files={"file": ("v31.pdf", pdf.read_bytes(), "application/pdf")}, headers=a)
    assert r.status_code == 200 and r.json()["status"] == "needs_review" and r.json()["version"] == "3.1"
    assert c.post("/console/api/documents", files={"file": ("v31.pdf", pdf.read_bytes(), "application/pdf")}, headers=a).status_code == 409
    # v3.0 keeps answering; v3.1 is invisible to workers
    sess = Session(db, machine="CNC-02"); sess.utterance("E-204"); o = sess.utterance("yes")
    assert "Step 1" in get_text(o) and sess.runner.p["doc_version"] == "3.0"
    # approval blocked while procedures await review
    assert c.post("/console/api/documents/MAN-CNC-002/3.1/approve", headers=s).status_code == 409
    for p in c.get("/console/api/procedures", headers=s).json():
        if p["doc_version"] == "3.1": assert c.post(f"/console/api/procedures/{p['id']}/approve", headers=s).status_code == 200
    r = c.post("/console/api/documents/MAN-CNC-002/3.1/approve", headers=s)
    assert r.status_code == 409 and "E-204" in r.json()["detail"]["lost"]                         # v3.1 dropped the alarm table: warned, not silent
    r = c.post("/console/api/documents/MAN-CNC-002/3.1/approve?acknowledge_lost=true", headers=s); assert r.status_code == 200 and r.json()["superseded"] == ["3.0"]
    st = {d["version"]: d["status"] for d in c.get("/console/api/documents", headers=s).json() if d["doc_id"] == "MAN-CNC-002"}
    assert st == {"3.0": "superseded", "3.1": "approved"}
    s2 = Session(db, machine="CNC-02"); s2.utterance("E-204"); o = s2.utterance("yes"); s2.utterance("next")
    assert s2.runner.p["doc_version"] == "3.1" and len(s2.runner.steps) == 3

def test_retirement_is_immediate_even_mid_walkthrough(c, app):
    db = DB(app); a = tok(c, "admin"); s = Session(db, machine="CNC-02"); s.utterance("E-204"); s.utterance("yes"); s.utterance("next")
    assert c.post("/console/api/documents/MAN-CNC-002/3.0/retire", headers=a).status_code == 200      # no review step
    o = s.utterance("next"); t = get_text(o)
    assert "withdrawn" in t and "Step 3" not in t and s.runner is None
    assert "walk you through" not in get_text(Session(db, machine="CNC-02").utterance("E-204"))
    assert not db.one("SELECT 1 x FROM identifier i JOIN document d ON d.doc_id=i.doc_id AND d.version=i.doc_version AND d.status='approved' WHERE i.key='SP-FAN-02' AND i.doc_id='MAN-CNC-002'")
    from plant_helper.retrieval import Retriever
    assert all(h["doc_id"] != "MAN-CNC-002" for h in Retriever(db).search("spindle chiller filter condenser fins"))

def test_upload_rejects_non_pdf_and_requires_admin(c, app):
    s, a = tok(c, "sue"), tok(c, "admin")
    assert c.post("/console/api/documents", files={"file": ("x.pdf", b"hello", "application/pdf")}, headers=a).status_code == 400
    assert c.post("/console/api/documents", files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")}, headers=s).status_code == 403

# ---------- people ----------
def test_people_rules(c, app):
    a = tok(c, "admin")
    assert c.post("/console/api/people", json=dict(name="X", role="supervisor", password="short"), headers=a).status_code == 400
    assert c.post("/console/api/people", json=dict(name="Y", role="supervisor", password="a-long-enough-password"), headers=a).status_code == 200
    w = c.post("/console/api/people", json=dict(name="Z", role="operator", kind="worker"), headers=a).json()["user_id"]
    wt = c.post(f"/console/api/people/{w}/worker-token", headers=a).json()["token"]
    with c.websocket_connect("/voice/live") as ws:
        ws.send_text(json.dumps(dict(type="auth", token=wt))); assert ws.receive_json()["events"][-1]["state"] == "resting"
    assert c.patch("/console/api/people/admin", json=dict(active=False), headers=a).status_code == 400
    assert c.patch(f"/console/api/people/{w}", json=dict(work_area="CNC bay 2"), headers=a).status_code == 200
