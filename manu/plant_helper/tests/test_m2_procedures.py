"""M2 done when: procedures' step counts and page refs agree with the source, failures are listed not dropped."""
import json, re, pymupdf
from plant_helper import procedures
from plant_helper.db import uj

def test_e204_vmc_matches_manual(db):
    p = db.one("SELECT * FROM procedure WHERE doc_id='MAN-CNC-002' AND section_ref='5.2'")
    steps = uj(p["steps"])
    assert len(steps) == 8 and all(s["source"]["page"] == 3 for s in steps)
    assert uj(p["applies_to_codes"]) == ["E-204"] and uj(p["applies_to_models"]) == ["VMC-650"]
    assert uj(p["preconditions"])[0] == dict(kind="loto", ref="SOP-EHS-007", before_step=5)
    assert steps[6]["on_fail"] == {"goto": 8} and steps[4]["on_fail"] == {"escalate": True}
    assert steps[7]["action"] == dict(kind="work_order", priority="high")
    assert "High" in "".join(s["instruction"] for s in steps[7:])

def test_every_step_page_and_bbox_found_in_source(db):
    """Automated human spot-check: each stored step's text begins inside its stored bbox on its stored page."""
    docs = {r["doc_id"]: r["path"] for r in db.q("SELECT doc_id, path FROM document")}
    bad = []
    for p in db.q("SELECT * FROM procedure"):
        pdf = pymupdf.open(docs[p["doc_id"]])
        for s in uj(p["steps"]):
            pg = pdf[s["source"]["page"] - 1]
            words = " ".join(s["instruction"].split()[:5])
            rects = pg.search_for(words)
            bb = pymupdf.Rect(*s["source"]["bbox"]) + (-3, -3, 3, 3)
            assert bb.y1 > bb.y0, (p["doc_id"], s["n"], "inverted bbox")
            if not any(bb.contains(r) for r in rects): bad.append((p["doc_id"], p["section_ref"], s["n"]))
    assert not bad, bad

def test_hmc_caution_gates_step_four(db):
    p = db.one("SELECT * FROM procedure WHERE doc_id='MAN-CNC-004' AND section_ref='4'")
    assert uj(p["preconditions"])[0]["before_step"] == 4        # CAUTION: 'Steps 4 and 6 need ... lockout'

def test_no_procedure_silently_dropped(db):
    assert db.report["procedures"] == 14
    stored = {r["doc_id"] for r in db.q("SELECT DISTINCT doc_id FROM procedure")}
    assert {"MAN-CNC-002", "MAN-CNC-004", "SOP-EHS-007", "SOP-MNT-014", "MAN-UTL-001"} <= stored

def _proc(**kw):
    base = dict(id="x", doc_id="MAN-TEST-001", doc_version="1", section_ref="1", title="t", applies_to_models=[], applies_to_codes=[],
                preconditions=[], on_success=None, on_failure=None, source={}, _span=(1, 1), _sec_pages=[1],
                steps=[dict(n=1, instruction="Do a.", speak_as="", safety=False, on_fail=None, source=dict(page=1, bbox=[0, 0, 1, 1])),
                       dict(n=2, instruction="Do b.", speak_as="", safety=False, on_fail=None, source=dict(page=1, bbox=[0, 0, 1, 1]))])
    base.update(kw); return base

def test_validator_rejects_and_lists(db):
    from plant_helper.db import DB
    d = DB()
    one = _proc(steps=_proc()["steps"][:1])
    dangling = _proc(); dangling["steps"][0]["on_fail"] = {"goto": 9}
    outside = _proc(); outside["steps"][1]["source"]["page"] = 7
    unflagged = _proc(); unflagged["steps"][1]["instruction"] = "Isolate the supply and bleed the line."
    zero = _proc(steps=[])
    stored, rejected = procedures.store(d, [one, dangling, outside, unflagged, zero])
    rules = {r for _, fl in rejected for sev, r, _ in fl if sev == "reject"}
    assert not stored and len(rejected) == 5
    assert {"single_step", "dangling_goto", "page_outside_section", "safety_flag", "no_steps"} <= rules
    assert d.one("SELECT COUNT(*) c FROM finding")["c"] >= 5            # listed for the console, not dropped

def test_isolation_without_lockout_precondition_goes_to_review():
    from plant_helper.db import DB
    d = DB(); p = _proc(); p["steps"][1].update(instruction="Isolate the supply and bleed the line.", safety=True)
    stored, rejected = procedures.store(d, [p])
    assert stored and d.one("SELECT status FROM procedure")["status"] == "needs_review"
    assert d.one("SELECT rule FROM finding")["rule"] == "missing_loto_precondition"
