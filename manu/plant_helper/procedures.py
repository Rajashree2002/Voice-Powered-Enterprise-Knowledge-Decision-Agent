"""Procedure extraction (once per document version) and mechanical validation.

The extractor here is deterministic and layout-driven: the corpus is clean vector PDF with bold
headings and indented numbered lists. `Extractor` is the seam where a Gemini pass plugs in for
messier documents; the validator below is what makes either safe to store.
"""
import re, uuid
from dataclasses import dataclass
from . import corpus, speech
from .identifiers import ALARM, models_in, norm_alarm
from .db import DB, j

ITEM = re.compile(r"^(\d+)\.\s+(\S.*)$")
BULLET = re.compile(r"^[•\-]\s*(\S.*)$")
ISOLATION = re.compile(r"\b(lock(?:ed)?[\s-]?out|lockout|LOTO|isolat\w+|stored energy|capacitors?|de-?energi[sz]e|bleed\w*|zero energy)\b", re.I)
GUARD = re.compile(r"\b(guard|interlock|light curtain|e-?stop|emergency stop)\w*\b", re.I)
ESCALATE = re.compile(r"\bescalat\w+|\braise a [^.]*work order\b", re.I)
FAIL_SIGNAL = re.compile(r"\b(indicates|means|fails? the test|escalate|rough)", re.I)
PROC_HEAD = re.compile(r"(steps|procedure|actions|checks|restoring|response|recovery|isolation)", re.I)
NOT_PROC = re.compile(r"(violation|kpi|record|training|definition|responsibilit|purpose|scope)", re.I)

@dataclass
class Item:
    n: int; text: str; page: int; bbox: list; end_page: int = 0

def _in_table(doc, ln):
    for pg, bb, _ in doc.tables:
        if pg == ln.page and ln.bbox[0] >= bb[0] - 2 and ln.bbox[2] <= bb[2] + 2 and ln.bbox[1] >= bb[1] - 2 and ln.bbox[3] <= bb[3] + 2:
            return True
    return False

def list_items(doc, sec):
    """Numbered (or bulleted) items in a section, with continuation lines merged."""
    items, cur, mode = [], None, None
    body = [l for l in sec.lines if not _in_table(doc, l)]
    for l in body:
        if l.bold: cur = None; continue
        m, b = ITEM.match(l.text), BULLET.match(l.text)
        base = min((x.x0 for x in body if ITEM.match(x.text) or BULLET.match(x.text)), default=0)
        if m and abs(l.x0 - base) < 6:
            n = int(m.group(1))
            if (not items and n == 1) or (items and n == items[-1].n + 1):
                cur = Item(n, m.group(2), l.page, list(l.bbox)); items.append(cur); mode = "num"; continue
        if b and abs(l.x0 - base) < 6 and mode != "num":
            cur = Item(len(items) + 1, b.group(1), l.page, list(l.bbox)); items.append(cur); mode = "bul"; continue
        if cur is not None and l.x0 > base + 4:
            cur.text += " " + l.text
            if l.page == cur.page:        # bbox stays on the page the step starts; a page break only records end_page
                cur.bbox = [min(cur.bbox[0], l.bbox[0]), cur.bbox[1], max(cur.bbox[2], l.bbox[2]), l.bbox[3]]
            else:
                cur.end_page = l.page
        elif cur is not None:
            cur = None
    return items

def _heading_text(secs, sec):
    """Title plus parent titles (5.2 inherits 'Spindle Fault E-204')."""
    ts = [sec.title]
    parts = sec.ref.split(".")
    for i in range(1, len(parts)):
        p = next((s for s in secs if s.ref == ".".join(parts[:i])), None)
        if p: ts.append(p.title)
    return " ".join(ts)

def _priority(text):
    m = re.search(r"\b(?:priority|P\d)\s*(High|Critical|Medium|Low)\b|\bP([123])\b", text, re.I)
    if m:
        if m.group(1): return m.group(1).lower()
        return {"1": "critical", "2": "high", "3": "medium"}[m.group(2)]
    return None

def _on_success_failure(doc_tables_by_id, codes):
    """Pull outcome language for an alarm from SOP-MNT-022's priority table, if loaded."""
    succ = fail = None
    for code in codes:
        for situation, priority in doc_tables_by_id.get(code, []):
            s = situation.lower()
            if "cleared" in s: succ = speech.shape(priority.replace("\n", " ")).rstrip(".") + "."
            if "persists" in s or "fails" in s: fail = f"Raise a work order, priority {_priority(priority) or 'high'}."
    return succ, fail

def build_priority_index(docs):
    idx = {}
    for d in docs:
        for pg, bb, tbl in d.tables:
            if tbl and tbl[0] and "situation" in " ".join((c or "").lower() for c in tbl[0]):
                for r in tbl[1:]:
                    if r and r[0] and r[1]:
                        for c in re.findall(r"E-\d{3}", r[0]):
                            idx.setdefault(c, []).append((re.sub(r"\s+", " ", r[0]), re.sub(r"\s+", " ", r[1])))
    return idx

def extract(doc: corpus.Doc, prio_idx=None):
    """Return [procedure dict] for every section that reads like a procedure."""
    secs = corpus.sections(doc)
    out = []
    for sec in secs:
        title_all = _heading_text(secs, sec)
        if NOT_PROC.search(sec.title) and not PROC_HEAD.search(sec.title): continue
        items = list_items(doc, sec)
        is_bullets = bool(items) and BULLET.match(next((l.text for l in sec.lines if BULLET.match(l.text)), "")) is not None and not any(ITEM.match(l.text) for l in sec.lines)
        if len(items) < 2: 
            if len(items) == 1: out.append(_proc(doc, sec, items, title_all, secs, prio_idx, reject=True))
            continue
        if is_bullets and not PROC_HEAD.search(sec.title): continue
        out.append(_proc(doc, sec, items, title_all, secs, prio_idx))
    return out

def _proc(doc, sec, items, title_all, secs, prio_idx, reject=False):
    codes = sorted({norm_alarm(m) for m in ALARM.finditer(title_all)})
    models = models_in(doc) or []
    steps = []
    first_iso = next((it.n for it in items if re.search(r"lock(?:ed)?[\s-]?out|LOTO|isolate the machine|isolate (?:under|per) SOP-EHS", it.text, re.I)), None)
    # a CAUTION/WARNING callout can name the steps that need lockout ("Steps 4 and 6 need ... lockout/tagout")
    sec_text = " ".join(l.text for l in sec.lines)
    cm = re.search(r"(?:CAUTION|WARNING)[:\s].*?Steps?\s+(\d+)(?:\s+(?:and|to|,)\s+(\d+))?[^.]*\.\s*[^.]*(?:lockout|LOTO|lock-out)", sec_text, re.I)
    if cm:
        named = [int(g) for g in cm.groups() if g]
        first_iso = min([first_iso] + named) if first_iso else min(named)
    iso_ref = next((m.group(0) for it in items for m in [re.search(r"SOP-EHS-00[78]", it.text) if re.search(r"isolate (?:under|per)", it.text, re.I) else None] if m), "SOP-EHS-007")
    last = items[-1]
    for it in items:
        spoken, more = speech.split_speech(it.text)
        s = dict(n=it.n, instruction=it.text, speak_as=spoken, speak_more=more, figure_id=None, expect=None,
                 on_fail=None, safety=bool(ISOLATION.search(it.text) or GUARD.search(it.text)),
                 source=dict(doc_id=doc.doc_id, page=it.page, bbox=it.bbox, **({"end_page": it.end_page} if it.end_page else {})))
        if ESCALATE.search(it.text) and it is last: s["action"] = dict(kind="work_order", priority=_priority(it.text) or "high")
        steps.append(s)
    # failure branches (heuristic; the validator checks they point somewhere real)
    lastn = items[-1].n
    if re.search(r"if .*(persists|fails)", last.text, re.I) and len(items) > 2:
        for s in steps[:-1]:
            if re.search(r"\b(idle|bearing|rough)\w*", s["instruction"], re.I) and FAIL_SIGNAL.search(s["instruction"]):
                s["on_fail"] = {"goto": lastn} if not re.search(r"escalat", s["instruction"], re.I) else {"escalate": True}
                s["expect"] = "no roughness, noise or limit breach"
    pre = []
    iso_exempt = doc.doc_id.startswith("SOP-EHS")
    if first_iso and not iso_exempt:
        pre.append(dict(kind="loto", ref=iso_ref, before_step=first_iso))
    for s in steps:
        m = re.search(r"at least (\d+(?:\.\d)?)\s*bar|(\d+(?:\.\d)?)\s*bar minimum", s["instruction"], re.I)
        if m and "air" in s["instruction"].lower():
            pre.append(dict(kind="measure", what="air", min=float(m.group(1) or m.group(2)), unit="bar", before_step=s["n"]))
    succ, fail = _on_success_failure(prio_idx or {}, codes)
    p = dict(id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc.doc_id}/{doc.version}/{sec.ref}")), doc_id=doc.doc_id, doc_version=doc.version,
             section_ref=sec.ref, title=f"{sec.title}".strip(), applies_to_models=models, applies_to_codes=codes,
             preconditions=pre, steps=steps, on_success=succ, on_failure=fail,
             source=dict(doc_id=doc.doc_id, page=sec.page, bbox=list(sec.bbox)), _span=(min(i.page for i in items), max(i.page for i in items)),
             _sec_pages=sorted({sec.page} | {l.page for l in sec.lines}))
    return p

# -------------------- validator --------------------
def validate(p: dict, ehs_has_loto=True):
    """Mechanical checks from the spec. Returns [(severity, rule, detail)]; any 'reject' blocks storage."""
    f = []
    steps = p["steps"]
    if len(steps) == 0: f.append(("reject", "no_steps", "Procedure has zero steps."))
    if len(steps) == 1: f.append(("reject", "single_step", "A one-step 'procedure' is not stored; review the source section."))
    nums = [s["n"] for s in steps]
    if nums != list(range(1, len(steps) + 1)): f.append(("reject", "numbering", f"Steps are not 1..n in order: {nums}"))
    for s in steps:
        if s["source"]["page"] not in p["_sec_pages"]:
            f.append(("reject", "page_outside_section", f"Step {s['n']} cites page {s['source']['page']}, outside {p['_sec_pages']}."))
        for k in ("goto",):
            of = s.get("on_fail") or {}
            if k in of and of[k] not in nums:
                f.append(("reject", "dangling_goto", f"Step {s['n']} on_fail goes to step {of[k]}, which does not exist."))
        if ISOLATION.search(s["instruction"]) and not s["safety"]:
            f.append(("reject", "safety_flag", f"Step {s['n']} mentions isolation but safety is false."))
        if ISOLATION.search(s["instruction"]) and not p["doc_id"].startswith("SOP-EHS"):
            lot = [x for x in p["preconditions"] if x["kind"] == "loto" and x.get("before_step", 1) <= s["n"]]
            if not lot:
                f.append(("high", "missing_loto_precondition", f"Step {s['n']} involves isolation or stored energy but no lockout precondition covers it."))
    return f

def store(db: DB, procs, force_review=False):
    stored, rejected = [], []
    for p in procs:
        fl = validate(p)
        rej = [x for x in fl if x[0] == "reject"]
        for sev, rule, detail in fl:
            db.x("INSERT INTO finding VALUES(?,?,?,?,?)", p["id"], p["doc_id"], sev, rule, detail)
        if rej:
            rejected.append((p, fl)); continue
        db.x("INSERT OR REPLACE INTO procedure VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", p["id"], p["doc_id"], p["doc_version"], p["section_ref"],
             p["title"], j(p["applies_to_models"]), j(p["applies_to_codes"]), j(p["preconditions"]), j(p["steps"]),
             p["on_success"], p["on_failure"], j(p["source"]),
             "needs_review" if force_review or any(x[0] == "high" for x in fl) else "approved")
        stored.append(p)
    return stored, rejected
