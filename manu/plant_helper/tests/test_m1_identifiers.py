"""M1 done when: asking for E-204 returns the right manual section in <50 ms with no embedding call."""
import sys, time
from plant_helper import identifiers
from plant_helper.retrieval import Bridge

def test_e204_fast_exact_no_embedding(db):
    sys.modules.pop("sentence_transformers", None)
    t = time.perf_counter()
    hits, _ = identifiers.lookup(db, "CNC 2-la E-204 varudhu", None)
    ms = (time.perf_counter() - t) * 1000
    alarms = [h for h in hits if h["kind"] == "alarm"]
    assert ms < 50, ms
    assert alarms and alarms[0]["doc_id"] == "MAN-CNC-002" and alarms[0]["procedure_id"]
    assert "sentence_transformers" not in sys.modules and "torch" not in sys.modules

def test_machine_disambiguates_hmc_vs_vmc(db):
    v, _ = identifiers.lookup(db, "E-204", "CNC-02")
    h, _ = identifiers.lookup(db, "E-204", "HMC-01")
    assert {x["doc_id"] for x in v} == {"MAN-CNC-002"}
    assert {x["doc_id"] for x in h} == {"MAN-CNC-004"}
    both, _ = identifiers.lookup(db, "E-204", None)
    assert len({x["doc_id"] for x in both}) == 2 and all(x["ambiguous"] for x in both)

def test_corpus_counts_match_spec(db):
    q = lambda k: db.q("SELECT DISTINCT key FROM identifier WHERE kind=?", k)
    assert len(q("part")) == 22 and len(q("document")) == 11     # spec said "roughly 24"; the corpus has 22 real part numbers
    keys = {r["key"] for r in q("alarm")}
    assert {"E-204", "E-205", "E-206", "E-207", "E-210", "E-130", "E-131", "E-132", "E-190", "E-191"} <= keys   # range expanded

def test_tolerant_scan_never_transliterates():
    for s in ("e 204", "E204", "alarm e-204 on cnc2", "E-204"):
        assert ("E-204", "alarm") in identifiers.scan(s)
    assert ("CNC-02", "machine") in identifiers.scan("CNC 2")

def test_language_bridge_keeps_codes_verbatim():
    def hostile(t):                       # a translator that mangles anything it can read
        return t.replace("ZQ0ZQ", "ZQ0ZQ").lower().replace("zq", "ZQ")
    def worse(t):                         # drops placeholders entirely
        import re; return re.sub(r"ZQ\d+ZQ", "", t) + " spindle problem"
    for tr in (hostile, worse, lambda t: t):
        out = Bridge(tr).to_english("CNC 2-la E-204 varudhu, SP-FLT-04 maathanum")
        assert "E-204" in out and "SP-FLT-04" in out and "CNC-02" in out or "CNC 2" in out
