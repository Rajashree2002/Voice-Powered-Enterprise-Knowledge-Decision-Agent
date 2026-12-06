"""M5 done when: the orb's state is driven entirely by the server."""
import json, pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from plant_helper import gateway

SECRET = "test-secret-not-default"

@pytest.fixture()
def client(db):
    return TestClient(gateway.create_app(db, secret=SECRET, pace=0))

def connect(client, role="technician", machine="CNC-02"):
    ws = client.websocket_connect("/voice/live").__enter__()
    ws.send_text(json.dumps(dict(type="auth", token=gateway.make_token(SECRET, "W-9", role), machine=machine)))
    first = ws.receive_json()
    assert first["events"][-1] == dict(type="state", state="resting", reason="connected")
    assert first["events"][0]["type"] == "config" and first["events"][0]["voice"] in ("browser", "gemini")
    return ws

def say(ws, text):
    ws.send_text(json.dumps(dict(type="transcript", text=text)))

def drain_turn(ws):
    """Frames of one turn: until a settled state (listening/showing/confirming) with no more pending."""
    frames, settled = [], {"listening", "showing", "confirming", "resting"}
    while True:
        fr = ws.receive_json(); frames.append(fr)
        st = [e["state"] for e in fr["events"] if e["type"] == "state"]
        if st and st[-1] in settled and st[-1] != "thinking": return frames

def evs(frames, t): return [e for f in frames for e in f["events"] if e["type"] == t]

def test_refuses_bad_auth_and_default_secret(db):
    c = TestClient(gateway.create_app(db, secret=SECRET, pace=0))
    with pytest.raises(WebSocketDisconnect) as e:
        with c.websocket_connect("/voice/live?token=anything") as ws:       # token in query string is ignored
            ws.send_text(json.dumps(dict(type="hello"))); ws.receive_text()
    assert e.value.code == 4401
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/voice/live") as ws:
            ws.send_text(json.dumps(dict(type="auth", token="forged"))); ws.receive_text()
    for bad in ("changeme", "", None):
        with pytest.raises(RuntimeError): gateway.create_app(db, secret=bad) if bad is not None else gateway.create_app(db, secret=None)

def test_expired_token_rejected():
    t = gateway.make_token(SECRET, "W", "operator", ttl=-5)
    assert gateway.check_token(SECRET, t) is None

def test_state_sequence_for_a_whole_turn(client):
    ws = connect(client)
    ws.send_text(json.dumps(dict(type="wake"))); assert ws.receive_json()["events"][0]["state"] == "listening"
    say(ws, "CNC 2-la E-204 varudhu")
    fr = drain_turn(ws)
    states = [e["state"] for e in evs(fr, "state")]
    assert states == ["thinking", "speaking", "showing"]
    fig = evs(fr, "figure")[0]; assert fig["highlight"] == "E-204" and any(a["label"] == "E-204" for a in fig["anchors"])
    sp = next(f for f in fr if any(e["type"] == "state" and e["state"] == "speaking" for e in f["events"]))
    assert any(e["type"] == "caption" and e["whose"] == "agent" for e in sp["events"])       # state+caption in one frame
    assert "E two zero four" in next(e for e in sp["events"] if e["type"] == "caption")["text"]  # code spoken, not transliterated away

def test_worker_caption_travels_with_thinking_state(client):
    ws = connect(client); say(ws, "E-204 on CNC 2")
    first = ws.receive_json()
    kinds = [(e["type"], e.get("state")) for e in first["events"]]
    assert ("caption", None) in kinds and ("state", "thinking") in kinds

def test_client_cannot_set_state(client):
    ws = connect(client)
    ws.send_text(json.dumps(dict(type="state", state="speaking")))          # ignored
    ws.send_text(json.dumps(dict(type="wake")))
    fr = ws.receive_json(); assert [e["state"] for e in fr["events"]] == ["listening"]

def test_quiet_socket_stays_quiet(client):
    ws = connect(client)
    ws.send_text(json.dumps(dict(type="auth", token="x")))     # stray message: no state change, no frame
    ws.send_text(json.dumps(dict(type="wake")))
    assert ws.receive_json()["events"][0]["state"] == "listening"

def test_safety_gate_over_socket_and_ui_confirm(client):
    ws = connect(client)
    say(ws, "E-204 CNC 2"); drain_turn(ws); say(ws, "yes"); drain_turn(ws)
    for _ in range(4): say(ws, "next"); fr = drain_turn(ws)
    cr = evs(fr, "confirm_required")[0]
    assert cr["kind"] == "safety_gate" and cr["rule"] == {"doc": "SOP-EHS-007"} and evs(fr, "state")[-1]["state"] == "confirming"
    assert not evs(fr, "step")
    ws.send_text(json.dumps(dict(type="ui_confirm", draft_token=cr["draft_token"])))     # on-screen Yes = same gate
    fr = drain_turn(ws); assert evs(fr, "step")[0]["n"] == 5

def test_work_order_flow_and_quarantine_of_early_yes(client, db):
    ws = connect(client); before = db.one("SELECT COUNT(*) c FROM work_order")["c"]
    say(ws, "raise a work order for E-204 spindle, yes submit it")          # yes in the same turn: must not submit
    fr = drain_turn(ws); cr = evs(fr, "confirm_required")[0]
    assert db.one("SELECT COUNT(*) c FROM work_order")["c"] == before and not evs(fr, "action_result")
    say(ws, "yes"); fr = drain_turn(ws)
    res = evs(fr, "action_result")[0]; assert res["status"] == "submitted" and res["id"].startswith("WO-") and res["draft_token"] == cr["draft_token"]
    say(ws, "yes")                                       # a stray second yes does not create a second order
    drain_turn(ws); assert db.one("SELECT COUNT(*) c FROM work_order")["c"] == before + 1

def test_barge_in_cuts_speech_and_keeps_step(db):
    app = gateway.create_app(db, secret=SECRET, pace=1.0)             # real pacing so there is something to interrupt
    c = TestClient(app); ws = connect(c)
    say(ws, "E-204 CNC 2"); 
    frames = []
    while True:
        fr = ws.receive_json(); frames.append(fr)
        if any(e.get("state") == "speaking" for e in fr["events"]): break
    ws.send_text(json.dumps(dict(type="barge_in")))
    nxt = ws.receive_json()
    assert nxt["events"][0] == dict(type="state", state="listening", reason="barge_in")

def test_internal_failure_never_blanks(db, client, monkeypatch):
    from plant_helper import session
    monkeypatch.setattr(session.Session, "utterance", lambda self, t: (_ for _ in ()).throw(RuntimeError("retrieval down")))
    ws = connect(client); say(ws, "anything")
    fr = ws.receive_json(); types = [e["type"] for e in fr["events"]]
    assert "error" in types and next(e for e in fr["events"] if e["type"] == "error")["speakable"]

def test_figure_assets_served_cached(client, db):
    f = db.one("SELECT id FROM figure WHERE kind='mixed' LIMIT 1")
    r = client.get(f"/figures/{f['id']}")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"] and r.headers["content-type"] == "image/png"
    t = db.one("SELECT id FROM figure WHERE kind='text' LIMIT 1")
    assert client.get(f"/figures/{t['id']}").json()["rows"]
    assert client.get("/figures/nope").status_code == 404

def test_tanglish_end_to_end_code_verbatim(client):
    ws = connect(client, role="operator", machine=None)
    say(ws, "CNC 2-la E-204 varudhu, chiller filter clean panniten, innum varudhu."); fr = drain_turn(ws)
    cap = [e["text"] for e in evs(fr, "caption") if e["whose"] == "agent"][0]
    assert "E two zero four" in cap and fr and evs(fr, "figure")[0]["highlight"] == "E-204"
