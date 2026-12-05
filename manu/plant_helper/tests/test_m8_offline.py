"""M8 server half: the bundle holds only approved, current procedures; offline confirmations replay safely."""
import json, pytest
from starlette.testclient import TestClient
from plant_helper import gateway
from plant_helper.gateway_auth import make_token
from plant_helper.session import Session

SECRET = "offline-test-secret-long-enough"

@pytest.fixture()
def env(fresh_db, tmp_path):
    a = gateway.create_app(fresh_db, secret=SECRET, pace=0, data_dir=tmp_path)
    c = TestClient(a); H = lambda w="W-1", role="technician": {"Authorization": "Bearer " + make_token(SECRET, w, role)}
    return fresh_db, c, H

def test_bundle_needs_a_worker_token(env):
    db, c, H = env
    assert c.get("/offline/bundle").status_code == 401
    assert c.get("/offline/bundle", headers=H("admin", "admin")).status_code == 401      # console tokens are not worker tokens
    assert c.get("/offline/bundle", headers=H()).status_code == 200

def test_bundle_is_only_approved_procedures_and_maps_codes(env):
    db, c, H = env
    b = c.get("/offline/bundle", headers=H()).json()
    assert 0 < len(b["procedures"]) <= 50
    assert all(db.one("SELECT status FROM procedure WHERE id=?", p["id"])["status"] == "approved" for p in b["procedures"])
    assert "E-204" in b["codes"] and all(any(p["id"] == i for p in b["procedures"]) for ids in b["codes"].values() for i in ids)
    p = next(p for p in b["procedures"] if p["id"] in b["codes"]["E-204"])
    assert p["preconditions"] and all("speak_as" in s for s in p["steps"])            # the lockout gate travels with the data

def test_version_changes_when_a_procedure_is_withdrawn_and_it_stops_being_offered(env):
    db, c, H = env
    v1 = c.get("/offline/bundle", headers=H()).json(); pid = v1["procedures"][0]["id"]
    db.x("UPDATE procedure SET status='rejected' WHERE id=?", pid)
    v2 = c.get("/offline/bundle", headers=H()).json()
    assert v2["version"] != v1["version"] and pid not in [p["id"] for p in v2["procedures"]]
    assert all(pid not in ids for ids in v2["codes"].values())

def test_most_asked_procedures_come_first(env):
    db, c, H = env
    s = Session(db, worker="W-1", machine="CNC-02"); s.utterance("CNC 2-la E-204 varudhu"); s.utterance("yes")
    first = c.get("/offline/bundle", headers=H()).json()["procedures"][0]["id"]
    assert first == s.runner.p["id"]

WO = lambda tok="tok_offline_000000001", **k: dict(token=tok, kind="work_order", confirmed_at=1.0, fields=dict(machine="CNC-02", fault="E-204 spindle", priority="high", **k))

def test_sync_is_idempotent_and_audited_as_offline(env):
    db, c, H = env
    r1 = c.post("/offline/sync", json=dict(items=[WO()]), headers=H()).json()["results"][0]
    r2 = c.post("/offline/sync", json=dict(items=[WO()]), headers=H()).json()["results"][0]      # dropped ack, client retries
    assert r1["ok"] and r1["status"] == "submitted" and r2["status"] == "already_submitted" and r1["order_id"] == r2["order_id"]
    assert db.one("SELECT COUNT(*) c FROM work_order")["c"] == 1
    a = db.one("SELECT * FROM audit WHERE event='submitted_offline'"); d = json.loads(a["detail"])
    assert a["worker"] == "W-1" and d["via"] == "offline_confirmation" and d["client_time"] == 1.0 and d["received"] > 1.0

def test_sync_rejects_bad_items_and_other_workers_tokens(env):
    db, c, H = env
    bad = [dict(token="short", kind="work_order", fields={}), dict(token="tok_offline_000000002", kind="work_order", fields=dict(machine="X", fault="y", priority="whenever")),
           dict(token="tok_offline_000000003", kind="delete_everything", fields={})]
    res = c.post("/offline/sync", json=dict(items=bad), headers=H()).json()["results"]
    assert [x["ok"] for x in res] == [False, False, False]
    c.post("/offline/sync", json=dict(items=[WO("tok_offline_000000004")]), headers=H("W-1"))
    other = c.post("/offline/sync", json=dict(items=[WO("tok_offline_000000004")]), headers=H("W-2")).json()["results"][0]
    assert other == dict(token="tok_offline_000000004", ok=False, reason="token_in_use")
    assert db.one("SELECT COUNT(*) c FROM work_order")["c"] == 1

def test_worker_identity_comes_from_the_token_not_the_body(env):
    db, c, H = env
    it = WO("tok_offline_000000005"); it["worker"] = "W-99"; it["fields"]["worker"] = "W-99"
    c.post("/offline/sync", json=dict(items=[it]), headers=H("W-1"))
    assert db.one("SELECT worker FROM draft WHERE token='tok_offline_000000005'")["worker"] == "W-1"
    assert c.post("/offline/sync", json=dict(items=[it]), headers=H("a", "viewer")).status_code == 401

def test_lockout_confirmation_is_recorded_not_turned_into_an_order(env):
    db, c, H = env
    r = c.post("/offline/sync", json=dict(items=[dict(token="tok_offline_000000006", kind="loto", confirmed_at=5, fields=dict(ref="SOP-EHS-007", procedure_id="P"))]), headers=H()).json()["results"][0]
    assert r["status"] == "recorded" and db.one("SELECT COUNT(*) c FROM work_order")["c"] == 0
    assert db.one("SELECT 1 FROM audit WHERE event='lockout_confirmed_offline'")

def test_retrieval_failure_degrades_loudly_and_does_not_guess(fresh_db):
    class Boom:
        def search(self, *a, **k): raise RuntimeError("index down")
    s = Session(fresh_db, worker="W-1", machine="CNC-02", retriever=Boom())
    out = s.utterance("why does the coolant smell odd")
    kinds = [n for n, p in out.events]
    assert "degraded" in kinds and any("cannot reach the manuals" in p.get("text", "") for n, p in out.events if n == "caption")
    assert fresh_db.one("SELECT 1 FROM audit WHERE event='retrieval_failed'")
