"""Spare-part stock from the spares master CSV (input/12_spares_master.csv) into plant.db's identifier table.

The manuals carry a spares table for only some parts; the CSV is the full spares master. Without this step, a part that is
only in the CSV (for example UT-DRN-01) is answered as "no stock record". Run by ingest_all.py after every rebuild, or alone:
    python spares.py            (stop app_server.py first, as for any re-ingest)
"""
import csv, json, os, pathlib, sys

PARENT = os.environ.get("PLANT_PARENT") or (str(pathlib.Path(__file__).resolve().parent) if (pathlib.Path(__file__).resolve().parent / "plant_helper").is_dir() else r"D:\build with gemini")
if PARENT not in sys.path: sys.path.insert(0, PARENT)
CSV = pathlib.Path(PARENT) / "input" / "12_spares_master.csv"


def apply(db, path=CSV) -> dict:
    """Updates every part row from the CSV (stock, minimum, bin, lead time); adds a row for a part no manual names."""
    from plant_helper.identifiers import spell_bin, _int
    from plant_helper.speech import shape, num
    path = pathlib.Path(path)
    if not path.exists(): return dict(updated=0, added=0, missing_csv=str(path))
    updated = added = 0
    for r in csv.DictReader(open(path, encoding="utf-8-sig")):
        pn = (r.get("part_no") or "").strip().upper()
        if not pn: continue
        desc = " ".join((r.get("description") or "").split())
        oh, mn = _int(r.get("on_hand")), _int(r.get("min_stock"))
        lead = f"{r.get('lead_time_days', '').strip()} days" if (r.get("lead_time_days") or "").strip() else ""
        binn, cls = (r.get("bin") or "").strip(), (r.get("class") or "").strip()
        stock = f"{num(oh)} on hand, minimum {num(mn)}" if oh is not None and mn is not None else "stock not recorded"
        summary = f"{shape(desc)}. Class {cls}. {stock}. Bin {spell_bin(binn)}. Lead time {shape(lead)}."
        extra = json.dumps(dict(on_hand=oh, min_stock=mn, bin=binn, lead=lead, criticality=cls, description=desc,
                                machine_type=(r.get("machine_type") or "").strip(), source="spares_master_csv"))
        if db.one("SELECT key FROM identifier WHERE key=? AND kind='part'", pn):
            db.x("UPDATE identifier SET summary=?, extra=? WHERE key=? AND kind='part'", summary, extra, pn); updated += 1
        else:
            doc = (r.get("defined_in") or "").strip() or None
            db.x("INSERT INTO identifier(key, kind, model_scope, summary, doc_id, page, bbox, extra) VALUES(?,?,?,?,?,?,?,?)",
                 pn, "part", json.dumps([m.strip() for m in (r.get("machine_type") or "").split(",") if m.strip()]), summary, doc, 1, "[0,0,0,0]", extra)
            added += 1
    return dict(updated=updated, added=added)


if __name__ == "__main__":
    from plant_helper.db import DB
    print("spares master:", apply(DB(pathlib.Path(__file__).with_name("plant_data") / "plant.db")))
