"""Rebuild plant_data/plant.db from every PDF in the manuals folder.  python ingest_all.py [pdf_folder]
The old copy is kept as plant_data/plant_backup.db."""
import os, pathlib, shutil, sys, time
PARENT = os.environ.get("PLANT_PARENT") or (str(pathlib.Path(__file__).resolve().parent) if (pathlib.Path(__file__).resolve().parent / "plant_helper").is_dir() else r"D:\build with gemini")
if PARENT not in sys.path: sys.path.insert(0, PARENT)
from plant_helper.db import DB
from plant_helper import ingest

pdfs = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else os.path.join(PARENT, "input"))
dbp = pathlib.Path(__file__).with_name("plant_data") / "plant.db"
if dbp.exists(): shutil.copy(dbp, dbp.with_name("plant_backup.db")); dbp.unlink()
db = DB(dbp); t = time.time()
figdir = dbp.parent / "figures"; figdir.mkdir(exist_ok=True)
rep = ingest.ingest_dir(db, pdfs, figures=True, out_dir=figdir)
extra = pathlib.Path(__file__).with_name("manuals_extra")          # documents added later (e.g. the controller reset SOP with pictures)
if extra.exists() and list(extra.glob("*.pdf")):
    r2 = ingest.ingest_dir(db, extra, figures=True, out_dir=figdir); print("extra manuals:", {k: (v if not isinstance(v, list) else len(v)) for k, v in r2.items()})          # figures = the manual pages/rows the worker UI shows next to answers
print(f"ingested {len(list(pdfs.glob('*.pdf')))} PDFs in {time.time()-t:.1f}s:", {k: (v if not isinstance(v, list) else len(v)) for k, v in rep.items()})
def bind_by_label(db):
    """A figure captioned 'Figure N (Step K): ...' belongs to step K of that document's procedure: exact, no guessing."""
    import json, re
    n = 0
    for p in db.q("SELECT id, doc_id, steps FROM procedure"):
        steps = json.loads(p["steps"]); changed = False
        for f in db.q("SELECT id, caption FROM figure WHERE doc_id=? AND caption LIKE '%(Step %'", p["doc_id"]):
            m = re.search(r"\(Step (\d+)\)", f["caption"] or "")
            st = m and next((x for x in steps if x["n"] == int(m.group(1))), None)
            if st and st.get("figure_id") != f["id"]: st["figure_id"] = f["id"]; changed = True; n += 1
        if changed: db.x("UPDATE procedure SET steps=? WHERE id=?", json.dumps(steps), p["id"])
    return n
print("figures bound by step label:", bind_by_label(db))
import spares                                                     # full spares master CSV: stock for every part, not only those in a manual's table
print("spares master:", spares.apply(db))
for r in db.q("select d.doc_id, d.status, (select count(*) from chunk k where k.doc_id=d.doc_id and k.doc_version=d.version) chunks from document d order by d.doc_id"):
    print(f"  {r['doc_id']:12} {r['status']:9} chunks={r['chunks']}")
print("identifiers:", {r['kind']: r['n'] for r in db.q("select kind, count(*) n from identifier group by kind")}, "| procedures:", db.one("select count(*) c from procedure")["c"])
if rep.get("rejected"): print("rejected procedures:", rep["rejected"][:5])
