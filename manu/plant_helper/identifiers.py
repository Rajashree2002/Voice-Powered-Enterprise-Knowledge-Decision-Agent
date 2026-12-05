"""Identifier index: exact-match keys (alarm, part, machine, doc). Never embedded."""
import re
from . import corpus
from .db import DB, j, uj

ALARM = re.compile(r"\bE[\s-]?(\d{3})\b", re.I)
PREFIXES = "SP|PL|UT|AT|AX|LB|CL|PN|CS|CP"        # part families; a bare two-letter word ("on HMC-01") is never a part
PART = re.compile(rf"\b({PREFIXES})[\s-]([A-Za-z]{{2,3}})[\s-](\d{{2}})\b", re.I)
DOCID = re.compile(r"\b(MAN|SOP|POL|EHS)[\s-]([A-Z]{3})[\s-](\d{3})\b", re.I)
ASSET = re.compile(r"\b(CNC|HMC|CMP|CNV)[\s-]?0?(\d{1,2})\b", re.I)
MODEL = re.compile(r"\b(VMC|HMC|CMP)[\s-]?(650|500|37)\b", re.I)

MODEL_OF = {"CNC": "VMC-650", "HMC": "HMC-500", "CMP": "CMP-37", "CNV": "chip conveyor"}

def norm_alarm(m): return f"E-{m.group(1)}"
def norm_part(m): return f"{m.group(1)}-{m.group(2)}-{m.group(3)}".upper()
def norm_doc(m): return f"{m.group(1)}-{m.group(2)}-{m.group(3)}".upper()
def norm_asset(m): return f"{m.group(1).upper()}-{int(m.group(2)):02d}"
def norm_model(m): return f"{m.group(1).upper()}-{m.group(2)}"

def scan(text: str):
    """Find every known-shape identifier in an utterance. Returns [(key, kind)]."""
    found, seen = [], set()
    for rx, fn, kind in ((ALARM, norm_alarm, "alarm"), (DOCID, norm_doc, "document"),
                         (PART, norm_part, "part"), (MODEL, norm_model, "machine"),
                         (ASSET, norm_asset, "machine")):
        for m in rx.finditer(text):
            k = fn(m)
            if (k, kind) not in seen:
                seen.add((k, kind)); found.append((k, kind))
    return found

def expand_range(s: str):
    m = re.fullmatch(r"E-(\d{3})\s+to\s+E-(\d{3})", s.strip())
    if m: return [f"E-{n}" for n in range(int(m.group(1)), int(m.group(2)) + 1)]
    return [x for x in re.findall(r"E-\d{3}", s)]

def models_in(doc: corpus.Doc):
    return sorted({norm_model(m) for m in MODEL.finditer(doc.title)})

def speak_alarm_summary(code, desc, response):
    from .speech import shape
    resp = re.sub(r"\s+", " ", response.replace("\n", " ")).strip()
    esc = "ESCALATE" in resp
    resp = re.sub(r";?\s*ESCALATE( if [^.;]*)?", lambda m: ("; escalate" + (m.group(1) or "")) if m.group(1) or ";" in m.group(0) else ". Escalate.", resp)
    d = re.sub(r"\s+", " ", desc.replace("\n", " ")).strip()
    return shape(f"{code}. {d}. {resp[0].upper() + resp[1:]}").rstrip(".") + "."

def index_document(db: DB, doc: corpus.Doc, hmc_shares_alarms=False):
    rows, models = [], models_in(doc)
    pages_bbox = lambda pg, bb: (pg, j(list(bb)))
    # 1. alarm tables
    for pg, bb, tbl in doc.tables:
        if not tbl or not tbl[0]: continue
        head = [(c or "").strip().lower() for c in tbl[0]]
        if head[:1] == ["code"] and "first response" in " ".join(head):
            for r in tbl[1:]:
                if not r or not r[0]: continue
                code_cell = r[0].replace("\n", " ")
                for k in expand_range(code_cell):
                    rows.append(dict(key=k, kind="alarm", model_scope=models, summary=speak_alarm_summary(k, r[1] or "", r[3] or ""),
                                     doc_id=doc.doc_id, page=pg, bbox=bb,
                                     extra=dict(description=re.sub(r"\s+", " ", (r[1] or "").replace("\n", " ")).strip(), response=re.sub(r"\s+", " ", (r[3] or "").replace("\n", " ")).strip())))
        # 2. spares master
        if head[:1] == ["part no."]:
            for r in tbl[1:]:
                if not r or not r[0]: continue
                pn = r[0].strip()
                desc = re.sub(r"\s+", " ", (r[1] or "").replace("\n", " "))
                cls = (r[2] or "").strip(); mn = (r[3] or "").strip(); oh = (r[4] or "").strip(); lt = (r[5] or "").strip(); binn = (r[6] or "").strip()
                from .speech import shape, num
                try: stock = f"{num(int(oh))} on hand, minimum {num(int(mn))}"
                except ValueError: stock = ""
                rows.append(dict(key=pn.upper(), kind="part", model_scope=models, doc_id=doc.doc_id, page=pg, bbox=bb,
                                 summary=f"{shape(desc)}. Class {cls}. {stock}. Bin {spell_bin(binn)}. Lead time {shape(lt)}.",
                                 extra=dict(on_hand=_int(oh), min_stock=_int(mn), bin=binn, lead=lt, criticality=cls, description=desc)))
    # 3. part numbers named in running text (not already in spares table)
    text = "\n".join(l.text for l in doc.lines)
    have = {r["key"] for r in rows}
    for m in PART.finditer(text):
        k = norm_part(m)
        if k not in have:
            have.add(k)
            ln = next((l for l in doc.lines if m.group(0) in l.text), None)
            rows.append(dict(key=k, kind="part", model_scope=models, doc_id=doc.doc_id,
                             page=ln.page if ln else 1, bbox=ln.bbox if ln else (0, 0, 0, 0), summary=f"Part {k}. It is mentioned in the manuals, but I have no stock record for it."))
    # 4. the document itself
    rows.append(dict(key=doc.doc_id, kind="document", model_scope=models, doc_id=doc.doc_id, page=1, bbox=(0, 0, 0, 0),
                     summary=f"{doc.doc_id}, version {doc.version}. {doc.title}."))
    # 5. machine / asset tags
    for m in ASSET.finditer(doc.title + " " + text):
        k = norm_asset(m)
        if k not in have:
            have.add(k)
            rows.append(dict(key=k, kind="machine", model_scope=[MODEL_OF.get(m.group(1).upper(), "")], doc_id=doc.doc_id, page=1, bbox=(0, 0, 0, 0),
                             summary=f"Asset {k}, a {MODEL_OF.get(m.group(1).upper(), 'machine')}."))
    for m in MODEL.finditer(doc.title):
        k = norm_model(m)
        if k not in have:
            have.add(k)
            rows.append(dict(key=k, kind="machine", model_scope=[k], doc_id=doc.doc_id, page=1, bbox=(0, 0, 0, 0),
                             summary=f"{k}. See {doc.doc_id}."))
    for r in rows:
        db.x("INSERT INTO identifier(key,kind,model_scope,procedure_id,summary,doc_id,page,bbox,extra,doc_version) VALUES(?,?,?,?,?,?,?,?,?,?)",
             r["key"], r["kind"], j(r["model_scope"]), None, r["summary"], r["doc_id"], r["page"], j(list(r["bbox"])), j(r.get("extra")), doc.version)
    return rows

def _int(s):
    try: return int(s)
    except (TypeError, ValueError): return None

def spell_bin(b):
    from .speech import digits
    return " ".join(digits(p) if p.isdigit() else p for p in b.split("-"))

# ---------- lookup ----------
def asset_to_model(key: str):
    m = re.match(r"(CNC|HMC|CMP|CNV)-", key)
    return MODEL_OF.get(m.group(1)) if m else None

def lookup(db: DB, text: str, machine: str | None = None):
    """Tier-one: exact identifier match. Returns ranked rows (alarm rows filtered by machine model)."""
    hits = []
    model = None
    if machine:
        model = asset_to_model(machine) or (machine if machine in ("VMC-650", "HMC-500") else None)
    for k, kind in scan(text):
        if kind == "machine" and not model:
            model = asset_to_model(k) or (k if k in ("VMC-650", "HMC-500", "CMP-37") else None)
    for k, kind in scan(text):
        rows = db.q("SELECT i.* FROM identifier i JOIN document d ON d.doc_id=i.doc_id AND d.version=i.doc_version AND d.status='approved' "
                    "WHERE i.key=? COLLATE NOCASE ORDER BY i.kind, (i.extra IS NULL)", k)
        for r in rows:
            r["model_scope"] = uj(r["model_scope"]); r["bbox"] = uj(r["bbox"]); r["extra"] = uj(r["extra"]) if r.get("extra") else None
            r["ambiguous"] = False
            hits.append(r)
    # model disambiguation for alarms
    out = []
    for r in hits:
        if r["kind"] == "alarm" and model and r["model_scope"] and model not in r["model_scope"]:
            continue
        out.append(r)
    alarm = [r for r in out if r["kind"] == "alarm"]
    if len(alarm) > 1:
        for r in alarm: r["ambiguous"] = not model
    return out, model
