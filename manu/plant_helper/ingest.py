"""Orchestrates ingest: documents -> identifiers -> procedures -> figures -> chunks."""
import glob, re, sys, time
from pathlib import Path
from . import corpus, identifiers, procedures
from .db import DB, j, uj

def ingest_dir(db: DB, pdf_dir, figures=True, out_dir=None, status="approved"):
    return ingest_files(db, sorted(glob.glob(str(Path(pdf_dir) / "*.pdf"))), figures, out_dir, status, dedupe=True)

def ingest_files(db: DB, paths, figures=True, out_dir=None, status="approved", dedupe=False):
    """status='approved' is the trusted seed; uploads come in as 'needs_review' with every procedure awaiting a supervisor."""
    docs = [corpus.load(f) for f in paths]
    for d in docs:
        db.x("INSERT OR REPLACE INTO document(doc_id,version,title,path,pages,status,sample_marking) VALUES(?,?,?,?,?,?,?)",
             d.doc_id, d.version, d.title, d.path, d.pages, status, d.sample_marking)
        identifiers.index_document(db, d)
        _chunks(db, d)
    _share_alarm_scope(db)
    prio = procedures.build_priority_index(docs)
    report = {"procedures": 0, "rejected": [], "review": []}
    for d in docs:
        stored, rej = procedures.store(db, procedures.extract(d, prio), force_review=(status != "approved"))
        report["procedures"] += len(stored)
        report["rejected"] += [(p["doc_id"], p["section_ref"], [x[1] for x in fl if x[0] == "reject"]) for p, fl in rej]
    if dedupe: _dedupe(db)
    _link_identifiers(db)
    if figures:
        from . import figures as fg
        report["figures"] = sum(fg.process_doc(db, d, out_dir) for d in docs)
        fg.bind_steps(db)
    return report

def _dedupe(db):
    db.x("DELETE FROM identifier WHERE kind='machine' AND rowid NOT IN (SELECT MIN(rowid) FROM identifier WHERE kind='machine' GROUP BY key)")
    db.x("DELETE FROM identifier WHERE kind='part' AND summary LIKE '%mentioned in%' AND key IN "
         "(SELECT key FROM identifier WHERE kind='part' AND summary NOT LIKE '%mentioned in%')")
    db.x("DELETE FROM identifier WHERE kind='part' AND rowid NOT IN (SELECT MIN(rowid) FROM identifier WHERE kind='part' GROUP BY key)")

def _share_alarm_scope(db):
    """MAN-CNC-004 states alarm numbers mean the same on both machines: extend the VMC table to HMC-500
    unless the HMC manual gives its own row for that code."""
    own = {r["key"] for r in db.q("SELECT key FROM identifier WHERE kind='alarm' AND doc_id='MAN-CNC-004'")}
    for r in db.q("SELECT rowid, key, model_scope FROM identifier WHERE kind='alarm' AND doc_id='MAN-CNC-002'"):
        if r["key"] not in own:
            ms = uj(r["model_scope"])
            if "HMC-500" not in ms: db.x("UPDATE identifier SET model_scope=? WHERE rowid=?", j(ms + ["HMC-500"]), r["rowid"])

ACTIVE_PROC = ("SELECT p.* FROM procedure p JOIN document d ON d.doc_id=p.doc_id AND d.version=p.doc_version "
               "WHERE p.status='approved' AND d.status='approved'")

def _link_identifiers(db, doc_id=None):
    """Point every alarm identifier at the procedure that handles it for its model. Same document version wins;
    among candidates the technician diagnostic procedure outranks operator immediate actions."""
    where = "WHERE kind='alarm'" + (" AND doc_id=?" if doc_id else "")
    allp = db.q("SELECT id, doc_id, doc_version, section_ref, title, applies_to_models, applies_to_codes, status FROM procedure WHERE status!='rejected'")
    for ident in db.q(f"SELECT rowid, key, model_scope, doc_id, doc_version FROM identifier {where}", *([doc_id] if doc_id else [])):
        ms = uj(ident["model_scope"])
        cands = [p for p in allp if ident["key"] in uj(p["applies_to_codes"]) and (not ms or set(uj(p["applies_to_models"])) & set(ms))]
        same = [p for p in cands if p["doc_id"] == ident["doc_id"] and p["doc_version"] == ident["doc_version"]]
        other = [p for p in cands if p["doc_id"] != ident["doc_id"]]
        pool = same or other
        pool.sort(key=lambda p: (0 if any(w in p["title"].lower() for w in ("diagnostic", "steps", "troubleshoot")) else 1, p["section_ref"]))
        if pool: db.x("UPDATE identifier SET procedure_id=? WHERE rowid=?", pool[0]["id"], ident["rowid"])

def _chunks(db, d):
    secs = corpus.sections(d)
    for s in secs:
        text = " ".join(l.text for l in s.lines if not procedures._in_table(d, l))
        if len(text) < 40: continue
        bb = [s.bbox[0], s.bbox[1], max(l.bbox[2] for l in s.lines), max(l.bbox[3] for l in s.lines)]
        db.x("INSERT INTO chunk(doc_id,doc_version,page,bbox,section,text) VALUES(?,?,?,?,?,?)", d.doc_id, d.version, s.page, j(bb), f"{s.ref} {s.title}", text)
    for pg, bb, tbl in d.tables:
        rows = ["; ".join((c or "").replace("\n", " ") for c in r) for r in tbl]
        db.x("INSERT INTO chunk(doc_id,doc_version,page,bbox,section,text) VALUES(?,?,?,?,?,?)", d.doc_id, d.version, pg, j(list(bb)), "table", "\n".join(rows))

if __name__ == "__main__":
    db = DB(sys.argv[2] if len(sys.argv) > 2 else "plant.db")
    t = time.time(); r = ingest_dir(db, sys.argv[1], out_dir=Path(sys.argv[3]) if len(sys.argv) > 3 else None)
    print(r, f"{time.time()-t:.1f}s")
