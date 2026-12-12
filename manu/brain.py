"""The plant brain, as a small function: turn(session_id, worker_text) -> what to say.

Reuses the old build's session/runner/gate/retrieval unchanged (imported from the plant_helper package).
Gemini is only the ears and mouth: this module decides every answer, so safety steps are never paraphrased.
"""
import json, os, pathlib, re, sys, threading

PLANT_PARENT = os.environ.get("PLANT_PARENT") or (str(pathlib.Path(__file__).resolve().parent) if (pathlib.Path(__file__).resolve().parent / "plant_helper").is_dir() else r"D:\build with gemini")      # the folder that CONTAINS plant_helper
if PLANT_PARENT not in sys.path: sys.path.insert(0, PLANT_PARENT)

from plant_helper.db import DB
from plant_helper.session import Session
from plant_helper.retrieval import Retriever

DB_PATH = pathlib.Path(__file__).with_name("plant_data") / "plant.db"        # our own copy: tests don't touch the old build's audit log
_lock = threading.Lock()
_db = _ret = None
_sessions: dict[str, Session] = {}

def _shared():
    global _db, _ret
    if _db is None:
        _db = DB(DB_PATH); _ret = Retriever(_db)
    return _db, _ret

_TICKET_LEAD = re.compile(r"^\s*(?:(?:please|can you|could you|i want to|i need to|i'd like to|let's|lets)\s+)*(?:raise|create|open|log|file|make|submit|put in|register)?\s*"
                          r"(?:me\s+)?(?:a\s+|an\s+)?(?:new\s+)?(?:(?:fault|breakdown|maintenance)\s+(?=ticket|work order|complaint))?(?:ticket|work order|wo|complaint|fault(?: log)?)\s*(?:for|about|on|regarding|that|:|,|-)?\s*(?:the\s+)?", re.I)
_PRIORITY_PHRASE = re.compile(r"[,.]?\s*priority\s*(?:is|of|:|as)?\s*(?:critical|high|medium|low|urgent)\s*[.!]?\s*$|[,.]?\s*(?:with\s+|at\s+|it'?s\s+|it is\s+|make it\s+)?(?:critical|high|medium|low|urgent)(?:\s+priority)?\s*[.!]?\s*$|\b(?:critical|high|medium|low|urgent)\s+priority\b", re.I)
_TICKET_TAIL = re.compile(r"[.,;!]?\s*(?:so\s+)?(?:please\s+)?(?:raise|create|open|log|file|submit)\s+(?:me\s+)?(?:a\s+|an\s+)?(?:new\s+)?(?:(?:fault|breakdown|maintenance)\s+)?(?:ticket|work order|complaint)\b.*$", re.I)
_TICKET_STOP = set("raise create open log file make submit ticket work order complaint fault please can could you for about on regarding the a an new it its is this that machine priority high medium low urgent critical me need want".split())

from plant_helper.gate import Gate

class ManuGate(Gate):
    """The old confirmation gate (same token, read-back, explicit-yes and audit rules) plus one more ticket kind:
    a purchase request for spare parts. It gets its own read-back and its own number series (PR-...)."""
    def readback(self, kind, f):
        if kind == "fix_note":
            from plant_helper.speech import shape
            return (f"I will save this fix for review. Machine: {f['machine']}. Fault: {shape(f['fault']) if f.get('fault') else 'not given'}. "
                    f"Fix: {f['fix']}. Shall I save it? Say yes or no.")
        if kind != "procurement": return super().readback(kind, f)
        from plant_helper.speech import shape
        items = f.get("items") or []
        listed = "; ".join(f"{shape(i['description'] or i['part'])}, quantity {i['qty']}" for i in items)
        return (f"I will raise a purchase request for {len(items)} item{'s' if len(items) != 1 else ''}: {listed}. "
                f"Priority: {f['priority']}. Shall I submit it? Say yes or no.")

    def confirm(self, token, turn, text=None, via="voice"):
        ok, status, payload = super().confirm(token, turn, text, via)
        if ok and status == "already_submitted" and not payload:       # a retried yes on a saved fix note: same answer, no second row
            r = self.db.one("SELECT id FROM fix_note WHERE draft_token=?", token)
            payload = r and dict(order_id=r["id"])
        return ok, status, payload

    def _submit(self, d, fields):
        if d["kind"] == "fix_note":                     # a technician's spoken fix: saved as pending, used only after an admin approves it
            import time as _t
            _fix_table(self.db)
            n = self.db.one("SELECT COUNT(*) c FROM fix_note")["c"] + 1
            oid = f"KN-{_t.strftime('%y%m%d', _t.gmtime(self.clock()))}-{n:04d}"
            f = json.loads(d["fields"]) if isinstance(d["fields"], str) else d["fields"]
            self.db.x("INSERT OR IGNORE INTO fix_note(id,draft_token,created,session_id,worker,machine,fault,fix,parts,spoken,status) VALUES(?,?,?,?,?,?,?,?,?,?,'pending')",
                      oid, d["token"], self.clock(), d["session_id"] or "", d["worker"] or "", f.get("machine", ""), f.get("fault", ""), f.get("fix", ""),
                      json.dumps(f.get("parts") or []), f.get("spoken", ""))
            self.db.x("UPDATE draft SET status='submitted' WHERE token=?", d["token"])
            return self.db.one("SELECT id FROM fix_note WHERE draft_token=?", d["token"])["id"]
        if d["kind"] != "procurement": return super()._submit(d, fields)
        import time as _t
        n = self.db.one("SELECT COUNT(*) c FROM work_order WHERE kind='procurement'")["c"] + 1
        oid = f"PR-{_t.strftime('%y%m%d', _t.gmtime(self.clock()))}-{n:04d}"
        self.db.x("INSERT OR IGNORE INTO work_order VALUES(?,?,?,?,?)", d["token"], oid, d["kind"], d["fields"], self.clock())
        self.db.x("UPDATE draft SET status='submitted' WHERE token=?", d["token"])
        return self.db.one("SELECT order_id FROM work_order WHERE draft_token=?", d["token"])["order_id"]

class ManuSession(Session):
    """The old brain's session, unchanged, except: purchase-request tickets (ManuGate), and one known quirk fixed: a ticket the
    worker describes in their own words ('raise a ticket for the spindle, it is making noise') used to take its fault from the last alarm."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.gate.__class__ = ManuGate
        self.last_parts = []                            # part numbers just listed to the worker ("order them" refers to these)
        self.offered_procure = False                    # asked "which parts should I order?"

    def _fields_from(self, text):
        from plant_helper import identifiers
        from plant_helper.retrieval import tok
        code_said = any(kd == "alarm" for _, kd in identifiers.scan(text))
        own = [t for t in tok(text) if t not in _TICKET_STOP and len(t) > 2 and not any(k.lower() == t for k, _ in identifiers.scan(text))]
        if own and not code_said:                       # the worker described the fault: use their words, not the last alarm
            saved, self.last_alarm = self.last_alarm, None
            try: f = super()._fields_from(text)
            finally: self.last_alarm = saved
            desc = _PRIORITY_PHRASE.sub("", _TICKET_LEAD.sub("", text, count=1)).strip(" ,.:-")
            m = _TICKET_TAIL.search(desc)
            if m and m.start() > 0: desc = desc[:m.start()].strip(" ,.:-")      # "<the fault>. Raise a ticket"
            if desc and desc.lower() not in ("it", "this", "that", "them", "for it", "for this"): f["fault"] = desc[0].upper() + desc[1:]
            return f
        return super()._fields_from(text)

def session(sid: str, machine="CNC-02", role="technician", worker="W-001") -> Session:
    with _lock:
        if sid not in _sessions:
            db, ret = _shared()
            _sessions[sid] = ManuSession(db, worker=worker, role=role, machine=machine, retriever=ret, session_id=sid)
        return _sessions[sid]

# "what is low on stock?", "any shortages?", "which spares are below minimum?" -> every part under its minimum, worst first
_LOW_STOCK = re.compile(r"(?<![a-z])(?:below (?:the )?min(?:imum)?|under (?:the )?min(?:imum)?|low (?:on )?stock|stock(?:s)? (?:is |are )?low|low stock|running (?:low|out)|"
                        r"out of stock|shortage|shortages|short on|reorder|re-order|need(?:s)? (?:re)?order(?:ing)?|stock (?:status|report|summary|check|levels?)|"
                        r"check (?:the )?stocks?|what(?:'s| is) low|which (?:spare|part)s? (?:are|is) (?:low|short))(?![a-z])", re.I)

def low_stock() -> list:
    """Every spare part whose stock on hand is below its minimum, worst shortfall first. Read-only."""
    import json
    db, _ = _shared()
    rows = []
    for r in db.q("SELECT key, extra FROM identifier WHERE kind='part' AND extra IS NOT NULL"):
        x = json.loads(r["extra"]) or {}
        if x.get("on_hand") is not None and x.get("min_stock") is not None and x["on_hand"] < x["min_stock"]:
            rows.append(dict(part=r["key"], description=x.get("description", ""), on_hand=x["on_hand"], min_stock=x["min_stock"],
                             bin=x.get("bin", ""), lead_time=x.get("lead", ""), criticality=x.get("criticality", "")))
    return sorted(rows, key=lambda p: (p["on_hand"] - p["min_stock"], p["part"]))

def _low_stock_turn(s, text):
    """A whole-inventory stock question (no single part named). Answered from the spares list; the voice phrases it."""
    from plant_helper.session import Out
    if (s.runner and not s.runner.ended) or s.pending_token or not _LOW_STOCK.search(text): return None
    from plant_helper import identifiers
    if [k for k, kd in identifiers.scan(text) if kd == "part"]: return None          # a named part: the normal part answer
    rows = low_stock(); o = Out(); s.turn += 1
    s.last_parts = [r["part"] for r in rows]
    s.gate.audit(s.sid, s.worker, "low_stock_list", dict(q=text[:200], parts=[r["part"] for r in rows]))
    o.caption(text, "worker")
    if not rows:
        return s._speak(o, "Good news: every spare part is at or above its minimum stock.", verbatim=False)
    def line(r): return f"{r['description']} ({r['part']}): {r['on_hand']} on hand, minimum {r['min_stock']}, lead time {r['lead_time']}, bin {r['bin']}"
    o.add("manual_view", dict(items=[dict(kind="table", title=f"Spares below minimum · {len(rows)} part{'s' if len(rows) != 1 else ''}", source="Spares master",
                                          rows=[["Part", "Description", "On hand", "Min", "Lead time", "Bin"]] +
                                               [[r["part"], r["description"], r["on_hand"], r["min_stock"], r["lead_time"], r["bin"]] for r in rows])]))
    return s._speak(o, f"{len(rows)} spare part{'s are' if len(rows) != 1 else ' is'} below minimum stock. " + ". ".join(line(r) for r in rows) +
                    ". I have put the list on your screen.", verbatim=False)

# ---------- purchase requests: "order them", "raise a ticket to buy the chiller flow switch", "procure the low-stock items" ----------
_PROCURE = re.compile(r"(?<![a-z])(?:purchase(?: order| request| requisition)?|procure(?:ment)?|requisition|indent|restock|re-stock|replenish(?:ment)?|"
                      r"buy|reorder|re-order|place (?:an |a |the )?orders?|(?<!work )order (?:more|new|them|it|these|those|this|that|all|some|parts?|spares?|stocks?|items?|materials?|for|the|a|an|\d+|one|two|three|four|five|six|ten)|"
                      r"get (?:more|new)|need (?:more|to order|to buy)|p\.?o\.?(?= |$))(?![a-z])", re.I)
_ALL_LOW = re.compile(r"(?<![a-z])(?:them|these|those|they|all|every(?:thing)?|low|critical|short|shortage|out of stock|below (?:the )?min(?:imum)?|less stock|very less)(?![a-z])", re.I)
_PRI_ONLY = re.compile(r"\b(critical|high|medium|low|urgent)\s+priority\b|\bpriority\s*(?:is|of|:|to|as)?\s*(critical|high|medium|low|urgent)\b|\b(urgent(?:ly)?|asap|immediately)\b", re.I)
_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "a couple of": 2, "a pair of": 2}

def _part_rows(keys) -> list:
    import json
    db, _ = _shared(); out = []
    for k in keys:
        r = db.one("SELECT key, extra FROM identifier WHERE key=? AND kind='part'", k)
        if not r: continue
        x = json.loads(r["extra"] or "null") or {}
        out.append(dict(part=r["key"], description=x.get("description", ""), on_hand=x.get("on_hand"), min_stock=x.get("min_stock"),
                        bin=x.get("bin", ""), lead_time=x.get("lead", ""), criticality=x.get("criticality", "")))
    return out

def _parts_named(text, segs=None, prefer=()) -> list:
    """Part numbers the worker named, by number ('SP-SW-11') or by name ('chiller flow switch'). Best match first."""
    from plant_helper import identifiers
    from plant_helper.retrieval import tok
    db, _ = _shared()
    keys = [k for k, kd in identifiers.scan(text) if kd == "part"]
    if segs is not None:
        for k in keys: segs[k] = next((g for g in re.split(r",|;|&|\band\b|\bplus\b", text, flags=re.I) if k.lower() in g.lower()), text)
    generic = {"stock", "stocks", "minimum", "spare", "spares", "part", "parts", "order", "purchase", "request", "ticket", "raise", "need", "more",
               "items", "item", "them", "these", "those", "please", "procure", "procurement", "buy", "place", "critical", "urgent", "priority", "high", "medium"}
    generic |= {"the", "and", "for", "all", "get", "can", "you", "its", "our", "new", "some", "few", "also", "with", "want", "like", "that", "this"}
    catalog = [(r["key"], set(tok(((json.loads(r["extra"]) or {}).get("description", "")).replace(",", " "))))
               for r in db.q("SELECT key, extra FROM identifier WHERE kind='part' AND extra IS NOT NULL AND extra != 'null'")]
    for seg in re.split(r",|;|&|\band\b|\bplus\b|\balong with\b|\bas well as\b", text, flags=re.I):   # "the drain valve and the ATC arm" -> two parts
        q = {t for t in tok(seg) if len(t) >= 3 and not t.isdigit() and t not in generic}
        if not q: continue
        scored = [(len(q & words), k) for k, words in catalog]
        top = max((n for n, _ in scored), default=0)
        best = [k for n, k in scored if n == top]
        if len(best) > 1 and any(k in prefer for k in best): best = [k for k in best if k in prefer]   # same name, several parts: the ones just listed
        if top >= 2 or (top == 1 and (len(q) == 1 or len(best) == 1)):
            if top == 1 and len(best) > 1: continue           # one common word matches several parts: too vague to order
            for k in best:
                if k not in keys: keys.append(k)
                if segs is not None and len(best) == 1: segs[k] = seg
    return keys

def _qty_for(text, row, only_one):
    """A quantity the worker said ('order 5 chiller flow switches'), else enough to bring stock back to its minimum (at least 1)."""
    if only_one:
        t = text.lower()
        m = re.search(r"(?<![a-z0-9-])(\d{1,4})(?![0-9-])\s*(?:x\s*|nos?\.?\s*|units?\s*|pieces?\s*|pcs\.?\s*)?(?:of\s+)?(?:the\s+)?[a-z]", t)
        if m: return int(m.group(1))
        for w, n in _NUM.items():
            if re.search(rf"(?<![a-z]){w}\s+(?!priority)[a-z]", t): return n
    if row.get("on_hand") is not None and row.get("min_stock") is not None:
        return max(row["min_stock"] - row["on_hand"], 1)
    return 1

def _procure_turn(s, text):
    """A purchase request for spare parts. Never touches a lockout gate; replaces a fault draft the worker is correcting
    ('no, it is not a fault, it is a purchase order'). Goes through the same gate: read-back, then an explicit yes."""
    from plant_helper.session import Out
    from plant_helper.gate import is_explicit_yes
    if s.pending_kind == "loto": return None
    if s.pending_kind == "procurement" and s.pending_token:             # draft waiting: a priority change edits it, anything else goes to the gate
        m = _PRI_ONLY.search(text)
        if not m or is_explicit_yes(text): return None
        p = next(g for g in m.groups() if g).lower(); p = "high" if p in ("urgent", "urgently", "asap", "immediately") else p
        new = s.gate.edit(s.pending_token, dict(priority=p), s.turn)
        if not new: return None
        o = Out(); s.turn += 1; o.caption(text, "worker")
        ntok, rb = new; s.pending_token = ntok
        f = json.loads(_shared()[0].one("SELECT fields FROM draft WHERE token=?", ntok)["fields"])
        return _readback(s, o, ntok, f, rb)
    wants = _PROCURE.search(text) or (s.offered_procure and _parts_named(text))
    if not wants: return None
    if s.runner and not s.runner.ended and not re.search(r"ticket|request|purchase|procure|order", text, re.I): return None
    segs = {}
    keys = _parts_named(text, segs, prefer=set(s.last_parts))
    if not keys and _ALL_LOW.search(text): keys = s.last_parts or [r["part"] for r in low_stock()]
    o = Out(); s.turn += 1; o.caption(text, "worker")
    s.gate.audit(s.sid, s.worker, "utterance", text, s.runner.p["id"] if s.runner else None, s.runner.n if s.runner else None)
    if not keys:
        s.offered_procure = True
        return s._speak(o, "Which parts should I order? Tell me the part names or numbers, or say all the low-stock items.", verbatim=False)
    s.offered_procure = False
    if s.pending_token and s.pending_kind == "work_order":           # the worker is correcting a fault draft into a purchase request
        s.gate.cancel(s.pending_token, text); s.pending_token = s.pending_kind = None
    rows = _part_rows(keys)
    m = _PRI_ONLY.search(text)
    if m: pr = next(g for g in m.groups() if g).lower(); pr = "high" if pr in ("urgent", "urgently", "asap", "immediately") else pr
    else: pr = "high" if any(r["on_hand"] == 0 and r["criticality"] == "A" for r in rows) else "medium"
    items = [dict(part=r["part"], description=r["description"], qty=_qty_for(segs.get(r["part"], text), r, r["part"] in segs or len(rows) == 1), on_hand=r["on_hand"],
                  min_stock=r["min_stock"], bin=r["bin"], lead_time=r["lead_time"]) for r in rows]
    f = dict(kind="procurement", machine=s.machine, priority=pr, items=items)
    tok, rb = s.gate.create(s.sid, s.worker, "procurement", f, s.turn)
    s.last_parts = keys
    return _readback(s, o, tok, f, rb)

def _readback(s, o, tok, f, rb):
    s.pending_token, s.pending_kind = tok, "procurement"
    o.add("draft", dict(draft_token=tok, kind="procurement", fields=f))
    o.add("confirm_required", dict(draft_token=tok, kind="procurement", spoken_readback=rb))
    s.gate.mark_readback(tok, s.turn)
    o.state("confirming", "draft_readback"); s.state = "confirming"
    o.caption(rb, verbatim=True)
    return o

# ---------- past repairs: 240 closed work orders (input/13_work_order_history.csv) plus fix notes an admin approved ----------
_HISTORY_ROWS = None
def _history_rows() -> list:
    global _HISTORY_ROWS
    if _HISTORY_ROWS is None:
        import csv
        f = pathlib.Path(PLANT_PARENT) / "input" / "13_work_order_history.csv"
        _HISTORY_ROWS = list(csv.DictReader(f.open(encoding="utf-8"))) if f.exists() else []
    return _HISTORY_ROWS

def _fix_table(db):
    db.x("""CREATE TABLE IF NOT EXISTS fix_note(id TEXT PRIMARY KEY, draft_token TEXT UNIQUE, created REAL, session_id TEXT, worker TEXT,
            machine TEXT, fault TEXT, fix TEXT, parts TEXT, spoken TEXT, status TEXT, reviewer TEXT, reviewed REAL, review_note TEXT)""")

def _code_in(text) -> str:
    m = re.search(r"\bE[\s-]?(\d{3})\b", text or "", re.I)
    return f"E-{m.group(1)}" if m else ""

def past_fixes(code: str, machine: str = "") -> dict:
    """What fixed this fault before: closed work orders with the same fault code, most common fix first, plus approved fix notes. Read-only."""
    from collections import Counter, defaultdict
    rows = [r for r in _history_rows() if r["fault_code"].upper() == code.upper()]
    if not rows: return dict(code=code, count=0, fixes=[], notes=[])
    by = defaultdict(list)
    for r in rows: by[r["corrective_action"].strip()].append(r)
    fixes = []
    for action, rs in sorted(by.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        mins = sorted(int(r["downtime_min"]) for r in rs if r["downtime_min"].isdigit())
        fixes.append(dict(fix=action, times=len(rs), typical_downtime_min=mins[len(mins) // 2] if mins else None,
                          parts=sorted({r["spares_used"] for r in rs if r["spares_used"]}), finding=Counter(r["findings"] for r in rs).most_common(1)[0][0],
                          last=max(r["closed_at"] for r in rs)[:10], on_this_machine=sum(1 for r in rs if machine and r["asset"] == machine)))
    db = _shared()[0]; _fix_table(db)
    notes = [dict(id=n["id"], machine=n["machine"], fix=n["fix"], parts=json.loads(n["parts"] or "[]"))
             for n in db.q("SELECT * FROM fix_note WHERE status='approved' AND UPPER(fault) LIKE ? ORDER BY reviewed DESC LIMIT 3", code.upper() + "%")]
    return dict(code=code, count=len(rows), on_this_machine=sum(1 for r in rows if machine and r["asset"] == machine),
                last=max(r["closed_at"] for r in rows)[:10], fixes=fixes[:4], notes=notes)

def history_lines(h: dict) -> list:
    """Short facts for the voice model to mention after a manual answer ('this has happened before ...')."""
    if not h or not h.get("count"): return []
    out = [f"Past work orders: {h['code']} was reported {h['count']} times" + (f", {h['on_this_machine']} of them on this machine" if h.get("on_this_machine") else "") +
           f", most recently on {h['last']}."]
    for f in h["fixes"][:3]:
        out.append(f"Fixed {f['times']} time{'s' if f['times'] != 1 else ''} by: {f['fix']}" + (f" (parts: {', '.join(f['parts'])})" if f["parts"] else "") +
                   (f", typical downtime {f['typical_downtime_min']} minutes." if f["typical_downtime_min"] else "."))
    for n in h.get("notes", []):
        out.append(f"Approved technician note {n['id']} ({n['machine']}): {n['fix']}")
    return out

_HISTORY_Q = re.compile(r"(?<![a-z])(?:happened before|(?:seen|had) (?:this|it|that) before|before\?|last time|previous(?:ly)?|past (?:repairs?|work orders?|fixes?|faults?|cases?|history)|"
                        r"repair history|fault history|work order history|history|similar (?:faults?|issues?|problems?|cases?)|what fixed|how (?:was|did) (?:it|this|they) (?:get )?fix|"
                        r"what did (?:they|we|maintenance) do|munnadi|munnaadi|mundhi|pehle|pichhli baar|pichli baar|last baar)(?![a-z])", re.I)

def _history_turn(s, text):
    """'Has this happened before?', 'what fixed E-204 last time?': answered from past work orders, with the table on screen."""
    from plant_helper.session import Out
    if (s.runner and not s.runner.ended) or s.pending_token or not _HISTORY_Q.search(text): return None
    code = _code_in(text) or (s.last_alarm or "")
    if not code:
        o = Out(); s.turn += 1; o.caption(text, "worker")
        return s._speak(o, "Which alarm or fault should I look up in the past work orders? Tell me the alarm code, for example E-204.", verbatim=False)
    h = past_fixes(code, s.machine); o = Out(); s.turn += 1
    s.last_alarm = code
    s.gate.audit(s.sid, s.worker, "past_repairs", dict(q=text[:200], code=code, count=h["count"]))
    o.caption(text, "worker")
    if not h["count"] and not h["notes"]:
        return s._speak(o, f"I found no past work orders for {code}.", verbatim=False)
    rows = [["Times", "What fixed it", "Typical downtime", "Parts", "Last"]] + [[f"{f['times']}×", f["fix"], f"{f['typical_downtime_min']} min" if f["typical_downtime_min"] else "", ", ".join(f["parts"]), f["last"]] for f in h["fixes"]]
    rows += [["Note", f"{n['fix']} ({n['id']})", "", ", ".join(n["parts"]), "approved"] for n in h["notes"]]
    o.add("manual_view", dict(items=[dict(kind="table", title=f"Past repairs · {code} · {h['count']} work orders", source="Work order history", rows=rows)]))
    return s._speak(o, " ".join(history_lines(h)) + " I have put the past repairs on your screen.", verbatim=False)

# ---------- spoken fix notes: "I fixed it, the flow switch was stuck, replaced SP-SW-11" -> pending note -> admin review ----------
_FIX = re.compile(r"(?<![a-z])(?:(?:i|we|i've|we've|i have|we have)\s+(?:just\s+)?(?:fixed|repaired|solved|resolved|sorted)|the fix (?:was|is)|(?:it|this) was fixed by|"
                  r"(?:record|log|save|note|capture|add)\s+(?:the |this |my |our |a )?(?:fix|repair|solution)|(?:add|save) (?:this|it) to the (?:knowledge|manual|notes)|"
                  r"fix note|sari panniten|sari pannitom|sari aachu|theek kar diya|thik kar diya|theek ho gaya|fix kar diya|fix panniten)(?![a-z])", re.I)

def _fix_turn(s, text):
    from plant_helper.session import Out
    from plant_helper import identifiers
    if (s.runner and not s.runner.ended) or s.pending_token or not _FIX.search(text): return None
    code = _code_in(text) or (s.last_alarm or "")
    parts = sorted({k for k, kd in identifiers.scan(text) if kd == "part"})
    fix = re.sub(r"^\s*(?:(?:please|can you|could you)\s+)?(?:record|log|save|note|capture|add)\s+(?:the |this |my |our |a )?(?:fix|repair|solution)\s*(?:for\s+\S+)?\s*[:,-]?\s*", "", text, flags=re.I).strip(" ,.:-")
    fix = re.sub(r"^\s*(?:(?:i|we)(?:'ve| have)?\s+(?:just\s+)?(?:fixed|repaired|solved|resolved|sorted)\s*(?:it|this|that|the machine|the fault|the problem|the issue)?\s*[,.:-]?\s*)", "", fix, flags=re.I).strip(" ,.:-") or fix
    o = Out(); s.turn += 1; o.caption(text, "worker")
    s.gate.audit(s.sid, s.worker, "utterance", text, None, None)
    if len(fix.split()) < 4:
        return s._speak(o, "Tell me what was wrong and what you did to fix it, and I will save it for review.", verbatim=False)
    f = dict(kind="fix_note", machine=s.machine, fault=code, fix=fix[0].upper() + fix[1:], parts=parts, spoken=text)
    tok, rb = s.gate.create(s.sid, s.worker, "fix_note", f, s.turn)
    s.pending_token, s.pending_kind = tok, "fix_note"
    o.add("draft", dict(draft_token=tok, kind="fix_note", fields=f))
    o.add("confirm_required", dict(draft_token=tok, kind="fix_note", spoken_readback=rb))
    s.gate.mark_readback(tok, s.turn)
    o.state("confirming", "draft_readback"); s.state = "confirming"
    o.caption(rb, verbatim=True)
    return o

def parts_for(query: str) -> list:
    """Spare-part facts (stock, minimum, bin, lead time) for any part number or name in the query. Read-only."""
    from plant_helper import identifiers
    from plant_helper.retrieval import tok
    db, _ = _shared()
    hits, _m = identifiers.lookup(db, query, None)
    out = [h["summary"] for h in hits if h["kind"] == "part"]
    generic = {"stock", "stocks", "minimum", "spare", "spares", "part", "parts", "hand", "below", "many", "much", "have", "level", "levels", "check", "what", "which", "there"}
    q = {t for t in tok(query) if len(t) >= 4 and not t.isdigit() and t not in generic}   # also match by name: "chiller flow switch" -> SP-SW-11
    if q:
        scored = []
        for r in db.q("SELECT key, summary, extra FROM identifier WHERE kind='part'"):
            words = set(tok((r["key"] + " " + r["summary"]).replace(",", " ")))
            n = len(q & words)
            if n >= 2 or (n == 1 and len(q) == 1): scored.append((n, r["summary"]))
        out += [s for _, s in sorted(scored, key=lambda x: -x[0])[:3] if s not in out]
    return out[:4]

_pidx = None
def _passage_index():
    """Our own BM25 over every approved chunk, indexed with its document title and section as well as its text.
    (The old retriever indexes section + text only; titles like 'Breakdown Reporting and Work Orders' are a strong signal.)"""
    global _pidx
    if _pidx is None:
        from rank_bm25 import BM25Okapi
        from plant_helper.retrieval import tok
        db, ret = _shared()
        titles = {r["doc_id"]: r["title"] for r in db.q("SELECT doc_id, title FROM document WHERE status='approved'")}
        rows = [r for r in ret.rows]
        docs = [tok(f"{titles.get(r['doc_id'], '')} {titles.get(r['doc_id'], '')} {r['doc_id']} {r['section']} {r['text']}") for r in rows]
        _pidx = (BM25Okapi(docs), rows, titles)
    return _pidx

def passages(query_en: str, k=5, min_score=1.0, max_chars=1600) -> list:
    """Top manual passages for a question, with source + page, for Gemini to answer from.
    Looser than the brain's own tier-two (which reads out the first two sentences of one chunk): the model judges relevance."""
    from plant_helper.retrieval import tok
    bm, rows, titles = _passage_index()
    q = tok(query_en)
    if not q: return []
    sc = bm.get_scores(q)
    out = []
    for i in sorted(range(len(sc)), key=lambda i: -sc[i])[:k]:
        if sc[i] < min_score: break
        r = rows[i]
        out.append(dict(doc=r["doc_id"], title=titles.get(r["doc_id"], ""), page=r["page"], section=r["section"], score=round(float(sc[i]), 1),
                        text=" ".join(r["text"].split())[:max_chars]))
    return out

_fidx = None
def _norm(words) -> set:
    """Word set for coverage checks: hyphenated ids also count as their parts (VMC-650 -> vmc, 650); trailing plural s dropped."""
    import re
    out = set()
    for w in words:
        for t in [w] + re.split(r"[^a-z0-9]+", w.lower()):
            if t: out.add(t[:-1] if len(t) > 3 and t.endswith("s") else t)
    return out

def _figure_index():
    """BM25 over everything the worker could ask to SEE: each table / figure (its cells, or the page text for picture-type regions)."""
    global _fidx
    if _fidx is None:
        import json
        from rank_bm25 import BM25Okapi
        from plant_helper.retrieval import tok
        db, ret = _shared()
        titles = {r["doc_id"]: r["title"] for r in db.q("SELECT doc_id, title FROM document WHERE status='approved'")}
        items, docs = [], []
        for f in db.q("SELECT * FROM figure"):
            if f["doc_id"] not in titles: continue
            rows = json.loads(f["content"]) if f["content"] else None
            if rows: body = " ".join(" ".join(str(c or "") for c in r) for r in rows)
            else: body = " ".join(c["text"] for c in db.q("SELECT text FROM chunk WHERE doc_id=? AND page=?", f["doc_id"], f["page"]))
            items.append(dict(id=f["id"], doc=f["doc_id"], page=f["page"], title=titles[f["doc_id"]], rows=rows, png=bool(f["asset_png"])))
            docs.append(tok(f"{titles[f['doc_id']]} {f['doc_id']} {body}")); items[-1]["words"] = _norm(docs[-1])
        _fidx = (BM25Okapi(docs), items)
    return _fidx

def _page_png(doc_id: str, page: int, mark: str = "") -> pathlib.Path:
    """Render one manual page (cached), with the best-matching passage highlighted."""
    import pymupdf
    out = DB_PATH.parent / "pages"; out.mkdir(exist_ok=True)
    f = out / f"{doc_id}_p{page}_{__import__('zlib').crc32(mark.encode()) if mark else 0}.png"
    if f.exists(): return f
    db, _ = _shared()
    path = db.one("SELECT path FROM document WHERE doc_id=? AND status='approved'", doc_id)["path"]
    d = pymupdf.open(path); pg = d[page - 1]
    for line in [l for l in (mark or "").split(". ") if l][:1]:
        for r in pg.search_for(" ".join(line.split())[:60]) or []: pg.add_highlight_annot(r)
    pg.get_pixmap(matrix=pymupdf.Matrix(1.7, 1.7)).save(str(f)); d.close()
    return f

def show(query: str, want: str = "auto", sid: str = "") -> dict:
    """What to put on the worker's screen for 'show me ...': tables / figures / pages from the manuals, best first.
    Returns {items: [{kind: table|image|page, title, doc, page, rows?|src?}], found}. Nothing here changes any state."""
    from plant_helper.retrieval import tok
    noise = {"show", "picture", "pictures", "image", "photo", "diagram", "display", "open", "list", "table", "please", "page", "pic", "figure", "figures", "images", "photos", "all", "every", "part", "code", "codes"}
    syn = {"error": "alarm", "errors": "alarm", "alarms": "alarm"}
    q = [syn.get(t, t) for t in tok(query) if t not in noise]
    out = []
    if want == "all":                                   # every picture of one document (the one being discussed, else the best match)
        import json
        doc = None
        sess = _sessions.get(sid)
        if q:
            bm, items = _figure_index(); sc = bm.get_scores(q)
            if len(sc) and max(sc) > 0: doc = items[max(range(len(sc)), key=lambda i: sc[i])]["doc"]
        if not doc and sess and sess.runner and not sess.runner.ended: doc = sess.runner.p["doc_id"]
        if not doc and sess and sess.last_figure:
            r = _shared()[0].one("SELECT doc_id FROM figure WHERE id=?", sess.last_figure); doc = r and r["doc_id"]
        if doc:
            db, _ = _shared(); title = db.one("SELECT title FROM document WHERE doc_id=?", doc)["title"]
            figs = sorted(db.q("SELECT * FROM figure WHERE doc_id=?", doc), key=lambda f: (f["page"], json.loads(f["bbox"])[1]))
            imgs = [f for f in figs if f["asset_png"]]
            for f in (imgs or [f for f in figs if f["content"]])[:12]:
                label = (f["caption"] or f"{doc} · page {f['page']}")
                if f["asset_png"]: out.append(dict(kind="image", title=label, doc=doc, page=f["page"], src=f"/figures/{f['id']}", source=title))
                else: out.append(dict(kind="table", title=label, doc=doc, page=f["page"], rows=json.loads(f["content"]), source=title))
        return dict(items=out, found=bool(out))
    if q:
        bm, items = _figure_index()
        sc = bm.get_scores(q)
        top = max(sc) if len(sc) else 0
        order = [i for i in sorted(range(len(sc)), key=lambda i: -sc[i]) if sc[i] > 0 and sc[i] >= 0.6 * top and len(_norm(q) & items[i]["words"]) / len(_norm(q)) >= (0.6 if items[i]["rows"] else 0.75)][:3]
        if want != "page":
            for i in order:
                it = items[i]; label = f"{it['doc']} · page {it['page']}"
                if it["rows"]: out.append(dict(kind="table", title=label, doc=it["doc"], page=it["page"], rows=it["rows"], source=it["title"]))
                elif it["png"]: out.append(dict(kind="image", title=label, doc=it["doc"], page=it["page"], src=f"/figures/{it['id']}", source=it["title"]))
        if want == "page" or not out:                       # no table matches: show the manual page itself, passage highlighted
            seen = set()
            for p in passages(" ".join(q) or query, k=4, min_score=2.0):
                if (p["doc"], p["page"]) in seen or len(_norm(q) & _norm(__import__('plant_helper.retrieval', fromlist=['tok']).tok(p["title"] + " " + p["text"]))) / len(_norm(q)) < 0.6: continue
                seen.add((p["doc"], p["page"]))
                out.append(dict(kind="page", title=f"{p['doc']} · page {p['page']}", doc=p["doc"], page=p["page"], source=p["title"],
                                src=f"/page/{p['doc']}/{p['page']}?mark={__import__('urllib.parse').parse.quote(p['text'][:60])}"))
    return dict(items=out[:3], found=bool(out))

_WORDNUM = {"one": 1, "first": 1, "two": 2, "second": 2, "three": 3, "third": 3, "four": 4, "fourth": 4, "five": 5, "fifth": 5,
            "six": 6, "sixth": 6, "seven": 7, "seventh": 7, "eight": 8, "eighth": 8, "nine": 9, "ninth": 9, "ten": 10}
_JUMP = re.compile(r"(?<![a-z])(?:(?:go|jump|take me|come|start|begin|continue|proceed|show me)(?: back| again| over)?(?: to| from| at| with)?(?: the)? |step |from )(?:step )?(\d+|[a-z]+)(?: step)?(?![a-z])|(start over|from the (?:beginning|start|top)|restart|first step|last step)", re.I)
def _jump_step(s, text):
    """'go back to the first step', 'start from step 1', 'go to step 4': jump the running walkthrough to that step (the runner still enforces any lockout gate)."""
    from plant_helper.session import Out
    r = s.runner
    if not r or r.ended or s.pending_token: return None
    if re.fullmatch(r"(?:and |ok(?:ay)? |so )?(?:then|what now|what next|proceed|carry on|after that|and then|go ahead)[\s.,!?]*", text.strip(), re.I):
        o = Out(); s.turn += 1; s.gate.audit(s.sid, s.worker, "utterance", text, r.p["id"], r.n); o.caption(text, "worker")
        return s._run("next", o)                          # "and then?" mid-walkthrough means next
    m = _JUMP.search(text)
    if not m: return None
    if m.group(2):
        w = m.group(2).lower(); n = 1 if w in ("start over", "restart") or "first" in w or "beginning" in w or "start" in w or "top" in w else len(r.steps)
    else:
        w = m.group(1).lower(); n = int(w) if w.isdigit() else _WORDNUM.get(w)
    if not n or not (1 <= n <= len(r.steps)): return None
    o = Out(); s.turn += 1
    s.gate.audit(s.sid, s.worker, "utterance", text, r.p["id"], r.n)
    o.caption(text, "worker")
    r.trail.append(0) if False else None
    return s._beat(r._serve(n, prefix="Going to that step."), o)

_INTENT = re.compile(r"(?<![a-z])(how (?:do|to|can)|steps?|procedure|walk me|guide me|step by step|reset|restart|re-?start|start up|shut ?down|change|replace)(?![a-z])", re.I)
_STOP = set("how do i to the a an of for me you please need want can tell show walk through guide step steps by procedure my our is it on in at and or with this that what should machine machines cnc vmc operator plant restart".split())
def _offer_by_name(s, text):
    """'how do I reset the controller': no alarm code, but a stored procedure is clearly about exactly that -> offer it (the worker says yes to start).
    Only when nothing else is in progress, and only when every distinctive word of the request appears in that procedure."""
    import json
    from plant_helper import identifiers
    from plant_helper.retrieval import tok
    from plant_helper.session import Out
    if (s.runner and not s.runner.ended) or s.pending_token or s.offered_procedure or getattr(s, "offered_wo", None): return None
    if not _INTENT.search(text) or [k for k, kd in identifiers.scan(text) if kd == "alarm"]: return None
    core = {t for t in tok(text) if t not in _STOP and len(t) > 2}
    if len(core) < 2: return None
    db, _ = _shared(); m = s.machine and identifiers.asset_to_model(s.machine)
    best = []
    for p in db.q("SELECT p.*, d.title dt FROM procedure p JOIN document d ON d.doc_id=p.doc_id AND d.version=p.doc_version WHERE p.status='approved' AND d.status='approved'"):
        if m and json.loads(p["applies_to_models"] or "[]") and m not in json.loads(p["applies_to_models"]): continue
        words = _norm(tok(" ".join([p["title"], p["dt"]] + [st["instruction"] for st in json.loads(p["steps"])])))
        if len(_norm(core) & words) / len(_norm(core)) >= 0.75: best.append((len(words), p))
    if len(best) != 1: return None                      # none, or ambiguous: let the normal path (manuals) answer
    p = best[0][1]; o = Out(); s.turn += 1
    s.gate.audit(s.sid, s.worker, "utterance", text, None, None)
    s.offered_procedure = p
    o.caption(text, "worker")
    return s._speak(o, f"I have a procedure for that: {p['title']}, from {p['doc_id']}. Shall I walk you through it?")

def turn(sid: str, text: str, **kw) -> dict:
    """Returns {say, verbatim, captions, step, confirm, events}. `say` is exactly what the voice must speak."""
    s = session(sid, **kw)
    with _lock:
        out = _jump_step(s, text) or _fix_turn(s, text) or _history_turn(s, text) or _procure_turn(s, text) or _low_stock_turn(s, text) or _offer_by_name(s, text) or s.utterance(text)
    _wording(out)
    say, verbatim, extra, step, confirm = [], True, [], None, None
    for name, p in out.events:
        if name == "caption" and p and p.get("whose") == "agent" and not p.get("partial"):
            if p.get("verbatim") is None and p["text"].startswith("Source:"): extra.append(p["text"]); continue
            say.append(p["text"]); verbatim = verbatim and p.get("verbatim", True) is not False
        elif name == "step": step = p
        elif name == "confirm_required": confirm = {k: p[k] for k in ("kind",) if k in p}
    # Exact wording only where it matters: lockout gates, work-order read-backs, and steps that carry a safety warning.
    # Everything else the voice may say freely (and in the worker's own language).
    exact = bool(confirm) or bool(step and step.get("safety"))
    # tells the model whether the next utterance (yes / next / repeat ...) must come back through the brain
    said = " ".join(say).strip()
    if said.startswith("Hello! Tell me an alarm code") and s.runner and not s.runner.ended:
        said = f"We are on step {s.runner.n} of {len(s.runner.steps)}. Say next, repeat or back, or tell me which step to go to."
    # A question about the manuals (the brain's tier two) or one it could not answer: instead of reading out the first two
    # sentences of one chunk, hand Gemini the best passages with their sources and let it answer from them.
    found = []
    if (extra or said.startswith("I do not have that in the manuals")) and not exact:
        from plant_helper.retrieval import tok
        if len(tok(text)) >= 3:
            found = passages(text)
        if found:
            s.offered_wo = None                       # the brain's "shall I raise a work order?" offer no longer stands
            s.gate.audit(s.sid, s.worker, "answer_from_passages", dict(q=text[:200], docs=[(p["doc"], p["page"]) for p in found]))
            said = ""
    busy = bool((s.runner and not s.runner.ended) or s.pending_token or s.offered_procedure or getattr(s, "offered_wo", None) or getattr(s, "offered_procure", False))
    # Past repairs as a second source: when the worker names an alarm (and nothing exact is being read out), add what fixed it before.
    history = []
    code = _code_in(text)
    if code and not exact and not any(n == "manual_view" and "Past repairs" in str(p) for n, p in out.events):
        history = history_lines(past_fixes(code, s.machine))
    return dict(say=said, verbatim=exact, in_progress=busy, step=step, confirm=confirm, notes=extra, passages=found,
                parts=(parts_for(text) if found else []), history=history, events=[n for n, _ in out.events], ui_events=ui_events(out))

def _wording(out):
    """The old brain's fixed sentences, in Manu's words: its name, and a submitted purchase request is not a work order."""
    for name, p in out.events:
        if name == "caption" and isinstance(p, dict) and p.get("whose") == "agent":
            t = p.get("text", "")
            if "plant helper" in t: t = t.replace("I am your plant helper", "I am Manu, your manufacturing assistant").replace("plant helper", "manufacturing assistant")
            if "Work order PR " in t: t = t.replace("Work order PR ", "Purchase request PR ")
            if "Work order KN " in t: t = t.replace("Work order KN ", "Fix note KN ").replace(" is submitted.", " is saved. An admin will review it before Manu uses it.")
            p["text"] = t

def ui_events(out) -> list:
    """The brain's events in the shape the worker UI renders: {type: 'step' | 'figure' | 'state' | 'caption' | ...}."""
    evs = [{"type": n, **(p if isinstance(p, dict) else {})} for n, p in out.events]
    for e in evs:                                          # the "ticket raised" card shows what was submitted, as stored
        if e["type"] == "action_result" and e.get("id") and "fields" not in e:
            import json
            r = _shared()[0].one("SELECT fields, created FROM work_order WHERE order_id=?", e["id"])
            if r: e["fields"] = json.loads(r["fields"]); e["created"] = r["created"]
    return evs

def event(sid: str, kind: str, token: str = None, **kw) -> dict:
    """Non-speech input: wake/tap, barge-in, and the on-screen Yes / Not yet buttons. Goes through the same gate as a spoken yes."""
    s = session(sid, **kw)
    with _lock:
        if kind in ("wake", "tap"): out = s.wake()
        elif kind == "barge_in": out = s.barge_in()
        elif kind == "end":                       # conversation over: forget walkthrough, offers and open drafts (a pending confirmation is cancelled, never confirmed)
            s.runner = None; s.offered_procedure = None; s.offered_wo = None; s.pending_token = None; s.pending_kind = None; s.last_figure = None; s.state = "resting"; s.offered_procure = False
            s.gate.audit(s.sid, s.worker, "conversation_ended", "worker finished"); return dict(say="", ui_events=[])
        elif kind == "ui_confirm": out = s.ui_confirm(token)
        elif kind == "ui_decline": out = s.ui_decline(token)
        else: raise ValueError("unknown event " + kind)
    _wording(out)
    say = " ".join(p["text"] for n, p in out.events if n == "caption" and p.get("whose") == "agent" and not p.get("partial")).strip()
    return dict(say=say, ui_events=ui_events(out))

def state_hint(sid: str) -> str:
    """One line for the voice model when a Gemini session (re)starts mid-conversation: the brain's state outlives the voice session."""
    s = _sessions.get(sid)
    if not s: return ""
    if s.pending_token:
        return "STATE: a confirmation is waiting for the worker's yes or no. in_progress=true: send EVERY worker utterance to ask_plant."
    if s.runner and not s.runner.ended:
        return (f"STATE: a procedure walkthrough is in progress (step {s.runner.n} of {len(s.runner.steps)}). "
                "in_progress=true: send EVERY worker utterance to ask_plant, including next, repeat, back, done, yes and no.")
    if s.offered_procedure or getattr(s, "offered_wo", None):
        return "STATE: an offer is waiting for the worker's yes or no. in_progress=true: send EVERY worker utterance to ask_plant."
    return ""

if __name__ == "__main__":      # python brain.py "E-204 alarm"   -> one turn, fresh session
    import uuid
    for line in sys.argv[1:] or ["hello"]:
        print("worker:", line); print("   ->", turn("cli-" + uuid.uuid4().hex[:6], line))
