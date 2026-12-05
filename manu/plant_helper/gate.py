"""Confirmation gate. Server-side, token-bound, idempotent, audited.

The model can create or edit a draft; it cannot submit one. Submission requires a *new* user input
after the read-back was delivered, containing an explicit yes (or the on-screen button, which is
treated as an input, never an authorisation shortcut).
"""
import re, secrets, time, json
from .db import DB, j, uj

YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|correct|confirm(ed)?|submit( it)?|go ahead|do it|haan|ha|han|aam|aama|aamam|sari|seri|theek hai|thik hai)\W*(please|pannunga|karo)?\W*$", re.I)
NO = re.compile(r"\b(no|nope|cancel|stop|don'?t|do not|nahi|nahin|illa|illai|venam|mat|wait|hold on)\b", re.I)
HEDGE = re.compile(r"\b(maybe|i think|not sure|um+|hmm+|but|actually|except|change|instead|wait|hold on|let me|probably|might)\b", re.I)

TTL = 600

def is_explicit_yes(text: str) -> bool:
    t = (text or "").strip()
    if not t or NO.search(t) or HEDGE.search(t): return False
    return bool(YES.match(t))

def is_no(text: str) -> bool:
    return bool(NO.search(text or ""))

class Gate:
    def __init__(self, db: DB, clock=time.time):
        self.db, self.clock = db, clock

    def audit(self, session, worker, event, detail="", procedure_id=None, step=None):
        self.db.x("INSERT INTO audit(ts,session_id,worker,event,detail,procedure_id,step) VALUES(?,?,?,?,?,?,?)",
                  self.clock(), session, worker, event, detail if isinstance(detail, str) else j(detail), procedure_id, step)

    def readback(self, kind, f):
        if kind == "loto":
            return f"Is the machine locked out and tagged under {f.get('ref', 'the lockout procedure')}? Say yes when it is."
        from .speech import shape
        what = "work order" if kind == "work_order" else "fault log entry"
        return (f"I will raise a {what}. Machine: {f['machine']}. Fault: {shape(f['fault'])}. Priority: {f['priority']}. "
                f"Shall I submit it? Say yes or no.")

    def create(self, session, worker, kind, fields, turn, procedure_id=None, step=None):
        tok = secrets.token_urlsafe(18)
        rb = self.readback(kind, fields)
        self.db.x("INSERT INTO draft VALUES(?,?,?,?,?,?,?,?,?)", tok, session, worker, kind, j(fields), rb, "drafted", self.clock(), None)
        self.audit(session, worker, "draft_created", dict(token=tok, kind=kind, fields=fields), procedure_id, step)
        return tok, rb

    def mark_readback(self, token, turn):
        """Called when the read-back has actually been delivered to the worker."""
        self.db.x("UPDATE draft SET status='read_back', spoken_turn=? WHERE token=? AND status='drafted'", turn, token)

    def edit(self, token, changes, turn):
        d = self._get(token)
        if not d or d["status"] in ("submitted", "void", "cancelled"): return None
        f = {**uj(d["fields"]), **changes}
        self.db.x("UPDATE draft SET status='void' WHERE token=?", token)
        self.audit(d["session_id"], d["worker"], "draft_voided_by_edit", dict(old=token, changes=changes))
        return self.create(d["session_id"], d["worker"], d["kind"], f, turn)

    def _get(self, token):
        return self.db.one("SELECT * FROM draft WHERE token=?", token)

    def confirm(self, token, turn, text=None, via="voice"):
        """Returns (ok, status, payload). Never raises for a bad yes; the audit trail records the refusal."""
        d = self._get(token)
        if not d: return False, "unknown_token", None
        sess, worker = d["session_id"], d["worker"]
        def refuse(reason):
            self.audit(sess, worker, "confirm_refused", dict(token=token, reason=reason, text=text, via=via)); return False, reason, None
        if d["status"] == "submitted":      # retry after dropped connection: same answer, no second row
            wo = self.db.one("SELECT * FROM work_order WHERE draft_token=?", token)
            return True, "already_submitted", wo and dict(order_id=wo["order_id"])
        if d["status"] in ("void", "cancelled"): return refuse("token_void")
        if self.clock() - d["created"] > TTL: return refuse("expired")
        if d["status"] != "read_back" or d["spoken_turn"] is None: return refuse("readback_not_delivered")
        if turn <= d["spoken_turn"]: return refuse("same_turn_as_readback")
        if via == "voice" and not is_explicit_yes(text): return refuse("not_explicit_yes")
        if via not in ("voice", "ui"): return refuse("bad_channel")
        fields = uj(d["fields"])
        if d["kind"] == "loto":
            self.db.x("UPDATE draft SET status='submitted' WHERE token=?", token)
            self.audit(sess, worker, "lockout_confirmed", dict(token=token, spoken=text, via=via, ref=fields.get("ref")), fields.get("procedure_id"), fields.get("before_step"))
            return True, "confirmed", dict(ref=fields.get("ref"))
        oid = self._submit(d, fields)
        self.audit(sess, worker, "submitted", dict(token=token, order_id=oid, consent_text=text if via == "voice" else "[on-screen button]", via=via))
        return True, "submitted", dict(order_id=oid)

    def _submit(self, d, fields):
        n = self.db.one("SELECT COUNT(*) c FROM work_order")["c"] + 1
        oid = f"WO-{time.strftime('%y%m%d', time.gmtime(self.clock()))}-{n:04d}"
        cur = self.db.x("INSERT OR IGNORE INTO work_order VALUES(?,?,?,?,?)", d["token"], oid, d["kind"], d["fields"], self.clock())
        self.db.x("UPDATE draft SET status='submitted' WHERE token=?", d["token"])
        return self.db.one("SELECT order_id FROM work_order WHERE draft_token=?", d["token"])["order_id"]

    def cancel(self, token, text=None):
        d = self._get(token)
        if d and d["status"] not in ("submitted", "void"):
            self.db.x("UPDATE draft SET status='cancelled' WHERE token=?", token)
            self.audit(d["session_id"], d["worker"], "draft_cancelled", dict(token=token, text=text))
