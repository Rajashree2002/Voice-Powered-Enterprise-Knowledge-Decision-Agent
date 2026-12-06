"""Procedure runner. Server-side step state; answers next/repeat/back without retrieval.

Safety preconditions gate the *procedure*, not the conversation: however the worker phrases the
request, a step with an unmet lockout precondition is never served.
"""
import json
from dataclasses import dataclass, field
from .db import uj

@dataclass
class Beat:
    speak: str = ""
    step: dict | None = None          # {n, total, instruction, procedure_id, safety, figure_id, source}
    gate: dict | None = None          # unmet precondition: {kind:'loto', ref, before_step}
    offer: dict | None = None         # work-order offer: {priority, fault}
    ended: bool = False
    figure_id: str | None = None
    reason: str = ""

class Runner:
    def __init__(self, procedure: dict, machine=None):
        self.p = procedure
        self.steps = uj(procedure["steps"]) if isinstance(procedure["steps"], str) else procedure["steps"]
        self.pre = uj(procedure["preconditions"]) if isinstance(procedure["preconditions"], str) else procedure["preconditions"]
        self.n = 0                  # current step number; 0 = not started
        self.done_lockout: set[str] = set()   # refs confirmed ('SOP-EHS-007')
        self.trail: list[int] = []
        self.ended = False
        self.machine = machine
        self.pending = None

    # ---- helpers
    def _step(self, n): return next(s for s in self.steps if s["n"] == n)

    def _unmet(self, n):
        for c in self.pre:
            if c["kind"] == "loto" and c.get("before_step", 1) <= n and c["ref"] not in self.done_lockout:
                return c
        return None

    def _serve(self, n, prefix=""):
        gate = self._unmet(n)
        if gate:
            self.pending = n
            return Beat(speak=f"Before this step the machine must be locked out and tagged, under {gate['ref'].replace('-', ' ')}. Is it locked out? Say yes when it is.",
                        gate=gate, reason="loto_required")
        s = self._step(n)
        self.n = n; self.pending = None
        self.trail.append(n)
        b = Beat(speak=(prefix + " " + f"Step {n}. " + s["speak_as"]).strip(),
                 step=dict(n=n, total=len(self.steps), instruction=s["instruction"], procedure_id=self.p["id"], safety=s["safety"],
                           figure_id=s.get("figure_id"), source=s["source"], speak_more=s.get("speak_more", "")),
                 figure_id=s.get("figure_id"))
        if s.get("action", {}).get("kind") == "work_order":
            b.offer = dict(priority=s["action"]["priority"], fault=self.p["title"])
            b.speak += " Shall I raise that work order?"
        return b

    # ---- commands
    def start(self):
        self.pending = None
        return self._serve(1)

    def next(self):
        if self.ended: return Beat(speak="That walkthrough is finished.", ended=True)
        if self.n == 0 or getattr(self, "pending", None):    # blocked at a gate: stay blocked
            return self._serve(self.pending or 1)
        if self.n >= len(self.steps): return self._finish()
        return self._serve(self.n + 1)

    def repeat(self):
        if self.n == 0: return Beat(speak="We have not started yet.")
        s = self._step(self.n)
        return Beat(speak=f"Step {self.n}. " + s["speak_as"], step=dict(n=self.n, total=len(self.steps), instruction=s["instruction"],
                    procedure_id=self.p["id"], safety=s["safety"], figure_id=s.get("figure_id"), source=s["source"], speak_more=s.get("speak_more", "")))

    def more(self):
        if self.n == 0: return Beat(speak="We have not started yet.")
        s = self._step(self.n)
        return Beat(speak=s.get("speak_more") or "That is everything for this step.")

    def back(self):
        if len(self.trail) < 2:
            return Beat(speak="You are at the first step." if self.n else "We have not started yet.")
        self.trail.pop(); prev = self.trail.pop()
        return self._serve(prev)

    def failed(self):
        """Worker reports the step did not resolve it / result out of range."""
        if self.n == 0: return Beat(speak="We have not started yet.")
        s = self._step(self.n)
        of = s.get("on_fail")
        if of and of.get("escalate"):
            return self._escalate("That points to a fault we should not repair here.")
        if of and "goto" in of:
            return self._serve(of["goto"], prefix="Understood.")
        if self.n >= len(self.steps): return self._escalate("The steps are used up.")
        return self._serve(self.n + 1, prefix="Okay, next.")

    def lockout_confirmed(self, ref=None):
        refs = [c["ref"] for c in self.pre if c["kind"] == "loto"]
        self.done_lockout.update([ref] if ref else refs)
        return self._serve(self.pending or 1)

    def _escalate(self, why):
        self.ended = True
        pr = self.p.get("on_failure") or ""
        prio = "critical" if "critical" in pr.lower() else "high"
        return Beat(speak=f"{why} Stop work and make the machine safe. Shall I raise a work order, priority {prio}?",
                    offer=dict(priority=prio, fault=self.p["title"]), ended=True, reason="escalate")

    def _finish(self):
        self.ended = True
        last = self._step(len(self.steps))
        if last.get("action", {}).get("kind") == "work_order":
            return self._escalate("That was the last step.")
        from . import speech
        msg = "That was the last step."
        if self.p.get("on_success"): msg += " If it is fixed: " + self.p["on_success"]
        return Beat(speak=msg, ended=True, reason="complete")
