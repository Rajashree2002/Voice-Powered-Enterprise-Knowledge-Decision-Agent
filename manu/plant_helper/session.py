"""The conversation brain. Owns all state; emits events; the client only renders.

Speech understanding is a seam: `understand()` is a small multilingual lexicon here, Gemini Live
in production. Nothing the lexicon or the model says can bypass the runner or the gate.
"""
import re, time, uuid
from dataclasses import dataclass, field
from . import identifiers, speech
from .db import DB, uj, j
from .gate import Gate, is_explicit_yes, is_no
from .retrieval import Retriever, Bridge
from .runner import Runner, Beat

def L(*w): return re.compile(r"\b(" + "|".join(w) + r")\b", re.I)
CMD = [
    ("repeat", L("repeat", "again", "say that again", "once more", "dobara", "phir se", "marubadi", "marupadi")),
    ("back",   L("back", "previous", "go back", "pichla", "pichhla", "munnadi", "mundhaiya")),
    ("more",   L("more detail", "tell me more", "explain", "why", "aur batao", "innum sollu")),
    ("fail",   L("didn'?t work", "did not work", "still", "not working", "no change", "same alarm", "nahi hua", "nahin hua", "illa", "innum varudhu", "abhi bhi")),
    ("next",   L("next", "continue", "done", "finished", "go on", "agla", "aage", "ho gaya", "adutha", "mudinjathu", "mudinchathu")),
    ("stop",   L("stop", "cancel", "never mind", "ruko", "bas", "nillu")),
]
WANT_STEPS = L("walk me through", "steps", "step by step", "guide me", "start", "procedure", "how do i fix", "fix it", "yes", "haan", "aama", "sari")
WANT_WO = L("work order", "raise a ticket", "raise a wo", "log (?:a )?fault", "log it", "ticket", "complaint")
_CHAT = [
    (L("how are you", "how's it going", "how are things", "how do you do"), "I am doing well, thank you. How can I help at the machine?"),
    (L("thanks", "thank you", "nandri", "shukriya", "dhanyavad"), "You are welcome. I am here if you need anything else."),
    (L("who are you", "what are you", "your name", "what can you do", "what do you do", "help me"),
        "I am your plant helper. I can walk you through procedures, look up alarm codes and parts, and raise work orders."),
    (L("bye", "goodbye", "good night", "see you", "that is all", "that's all"), "Take care, and stay safe."),
    (L("hi", "hello", "hey", "good morning", "good afternoon", "good evening", "vanakkam", "namaste", "namaskar"),
        "Hello! Tell me an alarm code or what is happening at the machine, and I will help."),
]
def _small_talk(text):
    t = text.strip()
    if len(t.split()) > 8: return None          # a real question, not chit-chat
    for rx, reply in _CHAT:
        if rx.search(t): return reply
    return None
PRIORITY = re.compile(r"\b(critical|high|medium|low|urgent)\b", re.I)

@dataclass
class Out:
    events: list = field(default_factory=list)
    def state(self, s, reason=""): self.events.append(("state", dict(state=s, reason=reason)))
    def caption(self, text, whose="agent", partial=False, verbatim=None):
        p = dict(text=text, whose=whose, partial=partial)
        if verbatim is not None: p["verbatim"] = verbatim        # True: the voice must say it exactly; False: may be localised
        self.events.append(("caption", p))
    def add(self, name, payload): self.events.append((name, payload))

class Session:
    def __init__(self, db: DB, worker="W-001", role="technician", machine=None, retriever=None, bridge=None, clock=time.time, session_id=None):
        self.db, self.worker, self.role, self.machine = db, worker, role, machine
        self.sid = session_id or str(uuid.uuid4())
        self.gate = Gate(db, clock)
        self.ret = retriever or Retriever(db)
        self.bridge = bridge or Bridge()
        self.turn = 0
        self.state = "resting"
        self.runner: Runner | None = None
        self.pending_token = None          # draft/gate awaiting a yes
        self.pending_kind = None
        self.last_alarm = None
        self.offered_procedure = None      # procedure offered after a tier-1 hit
        self.last_figure = None
        self.gate.audit(self.sid, worker, "session_started", dict(role=role, machine=machine))

    # ---------- events in ----------
    def wake(self):
        o = Out(); self.state = "listening"; o.state("listening", "wake"); return o

    def tap(self): return self.wake()

    def barge_in(self):
        o = Out(); self.state = "listening"; o.state("listening", "barge_in"); return o

    def ui_confirm(self, token):
        self.turn += 1
        return self._confirm(token, None, "ui")

    def ui_decline(self, token):
        self.turn += 1
        o = Out(); o.state("thinking", "ui_decline")
        if token != self.pending_token: return self._speak(o, "That is no longer waiting for an answer.")
        return self._answer_gate("no", o)

    def utterance(self, text: str):
        """A final transcript from the worker."""
        self.turn += 1
        _t0 = time.perf_counter()
        o = self._utterance(text)
        self.gate.audit(self.sid, self.worker, "turn_ms", f"{(time.perf_counter() - _t0) * 1000:.1f}")
        return o

    def _utterance(self, text):
        o = Out()
        o.caption(text, "worker")
        o.state("thinking", "utterance")
        self.state = "thinking"
        self.gate.audit(self.sid, self.worker, "utterance", text, self.runner.p["id"] if self.runner else None, self.runner.n if self.runner else None)
        # 1. a gate or draft is waiting on this turn
        if self.pending_token:
            return self._answer_gate(text, o)
        # 2. active walkthrough: commands are answered from memory, no retrieval
        if self.runner and not self.runner.ended and not self._still_active():
            self.runner = None
            return self._speak(o, "That procedure has just been withdrawn, so I have stopped. I will not guess. Shall I raise a work order instead?")
        if self.runner and not self.runner.ended:
            cmd = self._command(text)
            if cmd: return self._run(cmd, o)
        # 3. work order intent
        if WANT_WO.search(text): return self._start_draft(text, o)
        # 4. tier one
        english = self.bridge.to_english(text)
        hits, model = identifiers.lookup(self.db, english, self.machine)
        if model and not self.machine and model in ("VMC-650", "HMC-500"): self._model_hint = model
        alarms = [h for h in hits if h["kind"] == "alarm"]
        if alarms: return self._alarm_answer(alarms, english, o)
        for code in [k for k, kd in identifiers.scan(english) if kd == "alarm"]:        # index gap: an approved procedure still answers
            procs = self.db.q("SELECT p.* FROM procedure p JOIN document d ON d.doc_id=p.doc_id AND d.version=p.doc_version "
                              "WHERE p.status='approved' AND d.status='approved' AND p.applies_to_codes LIKE ?", f'%"{code}"%')
            m = (self.machine and identifiers.asset_to_model(self.machine)) or getattr(self, "_model_hint", None) or model
            if m: procs = [x for x in procs if m in uj(x["applies_to_models"])]      # never offer another machine's procedure
            if procs:
                self.last_alarm = code; self.offered_procedure = procs[0]
                return self._speak(o, f"{speech.spell_code(code)}. I have a procedure for that: {speech.shape(procs[0]['title'])}. Shall I walk you through it?")
        parts = [h for h in hits if h["kind"] == "part"]
        if parts: return self._part_answer(parts, o)
        docs = [h for h in hits if h["kind"] == "document"]
        if docs: return self._speak(o, docs[0]["summary"], show=self._doc_figure(docs[0]))
        # offered procedure + "yes"
        if self.offered_procedure and WANT_STEPS.search(text) and not hits:
            return self._begin(self.offered_procedure, o)
        # small talk: greetings, thanks, who are you. Never reached mid-walkthrough or while a gate waits.
        chat = _small_talk(english)
        if chat: return self._speak(o, chat)
        # 5. tier two
        return self._tier_two(english, o)

    def _still_active(self):
        r = self.db.one("SELECT 1 x FROM procedure p JOIN document d ON d.doc_id=p.doc_id AND d.version=p.doc_version WHERE p.id=? AND p.status='approved' AND d.status='approved'", self.runner.p["id"])
        return bool(r)

    # ---------- answers ----------
    def _command(self, text):
        for name, rx in CMD:
            if rx.search(text): return name
        return None

    def _run(self, cmd, o):
        r = self.runner
        if cmd == "stop":
            self.runner = None
            return self._speak(o, "Okay, I have stopped. Tell me when you want to continue.", verbatim=False)
        beat = dict(next=r.next, repeat=r.repeat, back=r.back, fail=r.failed, more=r.more)[cmd]()
        return self._beat(beat, o)

    def _beat(self, b: Beat, o: Out):
        if b.gate:
            c = b.gate
            tok, rb = self.gate.create(self.sid, self.worker, "loto", dict(ref=c["ref"], procedure_id=self.runner.p["id"], before_step=c.get("before_step")), self.turn,
                                       self.runner.p["id"], c.get("before_step"))
            self.pending_token, self.pending_kind = tok, "loto"
            o.add("confirm_required", dict(draft_token=tok, kind="safety_gate", rule=dict(doc=c["ref"]), spoken_readback=b.speak))
            self.gate.mark_readback(tok, self.turn)
            o.state("confirming", "safety_gate"); self.state = "confirming"
            o.caption(b.speak)
            self.gate.audit(self.sid, self.worker, "runner_blocked", dict(ref=c["ref"]), self.runner.p["id"], c.get("before_step"))
            return o
        if b.step:
            o.add("step", b.step)
            self._show_step_figure(b, o)
        if b.offer:
            o.state("speaking", "step"); self.state = "speaking"; o.caption(speech.speakable(b.speak.replace(" Shall I raise that work order?", "")), verbatim=True)
            return self._offer_draft(b, o)
        o.state("speaking", b.reason or "step"); self.state = "speaking"
        o.caption(speech.speakable(b.speak), verbatim=True)
        if b.ended and self.runner: self.gate.audit(self.sid, self.worker, "procedure_ended", b.reason, self.runner.p["id"], self.runner.n)
        return self._settle(o, "showing" if self.last_figure else "listening")

    def _show_step_figure(self, b, o):
        fid = b.figure_id
        if fid:
            f = self.db.one("SELECT id, caption, anchors, kind FROM figure WHERE id=?", fid)
            if f:
                self.last_figure = fid
                o.add("figure", dict(figure_id=fid, asset=f"/figures/{fid}", caption=f["caption"], anchors=uj(f["anchors"]), highlight=None))
        elif self.last_figure and b.step and b.step.get("figure_id") is None:
            o.add("figure", None); self.last_figure = None

    def _settle(self, o, nxt):
        o.state(nxt, "turn_complete"); self.state = nxt; return o

    def _speak(self, o, text, show=None, verbatim=True):
        if show: o.add("figure", show); self.last_figure = show["figure_id"]
        o.state("speaking", "answer"); self.state = "speaking"
        o.caption(speech.speakable(text), verbatim=verbatim)
        return self._settle(o, "showing" if show else "listening")

    def _pick_alarm(self, alarms):
        by_proc = []
        for a in alarms:
            if a["procedure_id"]:
                by_proc.append(a)
        pool = by_proc or alarms
        models = {m for a in pool for m in a["model_scope"]}
        return pool

    def _alarm_answer(self, alarms, english, o):
        code = alarms[0]["key"]
        self.last_alarm = code
        distinct = {a["doc_id"] for a in alarms}
        if len(distinct) > 1 and not self.machine and not getattr(self, "_model_hint", None):
            return self._speak(o, f"{speech.spell_code(code)} reads on both the V M C six fifty and the H M C five hundred, and the steps differ. Which machine are you at?")
        a = alarms[0]
        if len(distinct) > 1:      # model known (from machine or utterance) but both rows survived: prefer the exact scope
            m = self.machine and identifiers.asset_to_model(self.machine) or getattr(self, "_model_hint", None)
            a = next((x for x in alarms if m in x["model_scope"] and len(x["model_scope"]) == 1), alarms[0])
        proc = self._procedure_for(a)
        self.offered_procedure = proc
        text = a["summary"]
        if proc: text += " Shall I walk you through it?"
        show = self._alarm_figure(a)
        o.add("caption", dict(text=f"{a['doc_id']} page {a['page']}", whose="agent", partial=False)) if False else None
        return self._speak(o, text, show)

    def _procedure_for(self, a):
        procs = self.db.q("SELECT p.* FROM procedure p JOIN document d ON d.doc_id=p.doc_id AND d.version=p.doc_version "
                          "WHERE p.status='approved' AND d.status='approved' AND p.applies_to_codes LIKE ?", f'%"{a["key"]}"%')
        procs = [p for p in procs if not uj(a["model_scope"]) or set(uj(p["applies_to_models"])) & set(uj(a["model_scope"]))]
        if not procs: return None
        op = [p for p in procs if "operator" in p["title"].lower()]
        tech = [p for p in procs if p not in op]
        if self.role == "operator" and op: return op[0]
        return (tech or op)[0] if self.role != "operator" else (op or tech)[0]

    def _alarm_figure(self, a):
        f = self.db.one("SELECT id, caption, anchors, bbox FROM figure WHERE doc_id=? AND page=? AND anchors LIKE ? AND kind IN ('mixed','colour_semantic','lineart','photo')", a["doc_id"], a["page"], f'%"{a["key"]}"%')
        if not f: return None
        return dict(figure_id=f["id"], asset=f"/figures/{f['id']}", caption=f["caption"] or f"{a['doc_id']} · page {a['page']}", anchors=uj(f["anchors"]), highlight=a["key"], region=uj(f["bbox"]))

    def _doc_figure(self, d): return None

    def _begin(self, proc, o):
        self.runner = Runner(proc, self.machine)
        self.offered_procedure = None
        self.gate.audit(self.sid, self.worker, "procedure_started", proc["title"], proc["id"], 0)
        return self._beat(self.runner.start(), o)

    def _part_answer(self, parts, o):
        p = parts[0]; ex = p.get("extra") or {}
        txt = p["summary"]
        if ex.get("on_hand") is not None and ex.get("min_stock") is not None and ex["on_hand"] < ex["min_stock"]:
            txt += " That is below the minimum, so it needs reordering."
        return self._speak(o, txt)

    def _tier_two(self, english, o):
        try:
            hits = self.ret.search(english)
        except Exception as ex:                      # retrieval down: say so once, do not guess, offer what still works
            self.gate.audit(self.sid, self.worker, "retrieval_failed", repr(ex)[:300])
            o.add("degraded", dict(mode="retrieval_unavailable", detail="The manuals search is unavailable. Procedures saved on this device still work."))
            return self._speak(o, "I cannot reach the manuals right now. I can still walk you through a saved procedure if you give me the alarm code.")
        if not hits:
            self.gate.audit(self.sid, self.worker, "no_source", english[:300])
            self.offered_wo = dict(fault=english[:200])
            return self._speak(o, "I do not have that in the manuals, so I will not guess. Shall I raise a work order so a technician can look at it?")
        h = hits[0]
        sent = speech.sentences(re.sub(r"\s+", " ", h["text"]))[:2]
        self.gate.audit(self.sid, self.worker, "answer_from", dict(doc=h["doc_id"], page=h["page"], section=h["section"], score=round(h["score"], 2)))
        o.add("caption", dict(text=f"Source: {h['doc_id']} page {h['page']}", whose="agent", partial=False))
        return self._speak(o, speech.shape(" ".join(sent)))

    # ---------- work orders ----------
    def _fields_from(self, text):
        machine = self.machine
        for k, kind in identifiers.scan(text):
            if kind == "machine" and k.split("-")[0] in ("CNC", "HMC", "CMP", "CNV"): machine = k
        m = PRIORITY.search(text)
        pr = (m.group(1).lower() if m else None)
        pr = {"urgent": "high"}.get(pr, pr)
        code = self.last_alarm or next((k for k, kd in identifiers.scan(text) if kd == "alarm"), None)
        fault = (f"{code} " if code else "") + re.sub(r"\s+", " ", text)[:160]
        if code: fault = self._fault_text(fault)
        return dict(machine=machine, fault=fault, priority=pr or "medium", kind="work_order")

    def _start_draft(self, text, o):
        f = self._fields_from(text)
        if not f["machine"]:
            self._need = f
            return self._speak(o, "Which machine is it?", verbatim=False)
        return self._offer_draft(Beat(offer=dict(priority=f["priority"], fault=f["fault"])), o, f)

    def _offer_draft(self, b, o, fields=None):
        if self.pending_token and self.pending_kind != "loto": self.gate.cancel(self.pending_token)
        f = fields or dict(machine=self.machine or (self.runner.machine if self.runner else None) or "unspecified", fault=self._fault_text(b.offer["fault"]),
                           priority=b.offer["priority"], kind="work_order")
        tok, rb = self.gate.create(self.sid, self.worker, "work_order", f, self.turn, self.runner.p["id"] if self.runner else None, self.runner.n if self.runner else None)
        self.pending_token, self.pending_kind = tok, "work_order"
        o.add("draft", dict(draft_token=tok, kind="work_order", fields=f))
        o.add("confirm_required", dict(draft_token=tok, kind="work_order", spoken_readback=rb))
        self.gate.mark_readback(tok, self.turn)
        o.state("confirming", "draft_readback"); self.state = "confirming"
        o.caption(rb, verbatim=True)
        return o

    def _fault_text(self, fallback):
        if self.last_alarm:
            r = self.db.one("SELECT extra FROM identifier WHERE key=? AND kind='alarm' AND extra IS NOT NULL", self.last_alarm)
            d = uj(r["extra"]).get("description") if r and r["extra"] else None
            return f"{self.last_alarm} {d}" if d else self.last_alarm
        return fallback

    def _answer_gate(self, text, o):
        tok = self.pending_token
        if self.pending_kind == "work_order":
            m = PRIORITY.search(text)
            if m and not is_explicit_yes(text) and not (is_no(text) and not m):
                new = self.gate.edit(tok, dict(priority={"urgent": "high"}.get(m.group(1).lower(), m.group(1).lower())), self.turn)
                if new:
                    ntok, rb = new; self.pending_token = ntok
                    f = uj(self.db.one("SELECT fields FROM draft WHERE token=?", ntok)["fields"])
                    o.add("draft", dict(draft_token=ntok, kind="work_order", fields=f))
                    o.add("confirm_required", dict(draft_token=ntok, kind="work_order", spoken_readback=rb))
                    self.gate.mark_readback(ntok, self.turn)
                    o.state("confirming", "draft_edited"); o.caption(rb)
                    return o
        if is_explicit_yes(text):
            return self._confirm(tok, text, "voice", o)
        if is_no(text):
            self.gate.cancel(tok, text); kind = self.pending_kind; self.pending_token = self.pending_kind = None
            if kind == "loto":
                return self._speak(o, "Okay. I will not continue until the machine is locked out. Tell me when it is.")
            return self._speak(o, "Okay, I have not submitted anything.", verbatim=False)
        # neither: do not submit, ask again; the pending draft stays alive
        self.gate.confirm(tok, self.turn, text, "voice")    # records the refusal in audit
        o.state("confirming", "need_explicit_yes"); self.state = "confirming"
        o.caption("I need a clear yes or no. Shall I go ahead?", verbatim=True)
        return o

    def _confirm(self, token, text, via, o=None):
        o = o or Out()
        ok, status, payload = self.gate.confirm(token, self.turn, text, via)
        if not ok:
            o.state("confirming", status); o.caption("I did not catch a clear yes. Say yes, or tap Yes on the screen."); return o
        kind = self.pending_kind
        self.pending_token = self.pending_kind = None
        if kind == "loto" or status == "confirmed":
            b = self.runner.lockout_confirmed(payload.get("ref"))
            return self._beat(b, o)
        o.add("action_result", dict(draft_token=token, status=status, id=payload["order_id"]))
        oid = payload["order_id"]
        self.state = "speaking"; o.state("speaking", "submitted")
        o.caption(f"Done. Work order {speech.digits(re.sub(r'[^0-9]', '', oid))[:0]}{oid.replace('-', ' ')} is submitted.")
        return self._settle(o, "listening")

    # ---------- what the language model may call ----------
    def tool_bridge(self):
        """The only functions exposed to the model. There is deliberately no submit/confirm here:
        the model can draft and edit, never authorise."""
        def lookup_identifier(text): return identifiers.lookup(self.db, text, self.machine)[0]
        def search_manuals(query): return self.ret.search(self.bridge.to_english(query))
        def check_stock(part):
            r = self.db.one("SELECT summary, extra FROM identifier WHERE key=? COLLATE NOCASE AND kind='part' AND extra IS NOT NULL", part)
            return r and dict(summary=r["summary"], **uj(r["extra"]))
        def draft_work_order(machine, fault, priority="medium"):
            tok, rb = self.gate.create(self.sid, self.worker, "work_order", dict(machine=machine, fault=fault, priority=priority, kind="work_order"), self.turn)
            return dict(draft_token=tok, status="drafted", spoken_readback=rb)
        def edit_draft(draft_token, **changes):
            r = self.gate.edit(draft_token, changes, self.turn)
            return r and dict(draft_token=r[0], status="drafted", spoken_readback=r[1])
        return dict(lookup_identifier=lookup_identifier, search_manuals=search_manuals, check_stock=check_stock,
                    draft_work_order=draft_work_order, edit_draft=edit_draft)
