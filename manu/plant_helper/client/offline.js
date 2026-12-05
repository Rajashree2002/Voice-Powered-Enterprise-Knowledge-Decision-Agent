// Offline: a cached copy of the approved procedures, a local runner that enforces the same lockout gate,
// and a queue of confirmations to send when the connection returns. No retrieval, no free-form answers:
// offline the helper only does what it can do exactly. Voice recognition in browsers is itself cloud-based,
// so offline input is the on-screen buttons and the text box, plus speech only if the device supports it locally.
const MODEL_OF = { CNC: 'VMC-650', HMC: 'HMC-500', CMP: 'CMP-37', CNV: 'chip conveyor' };
const L = (...w) => new RegExp('\\b(' + w.join('|') + ')\\b', 'i');
export const CMD = [   // same lexicon and order as the server's session.py
  ['repeat', L('repeat', 'again', 'say that again', 'once more', 'dobara', 'phir se', 'marubadi', 'marupadi')],
  ['back',   L('back', 'previous', 'go back', 'pichla', 'pichhla', 'munnadi', 'mundhaiya')],
  ['more',   L('more detail', 'tell me more', 'explain', 'why', 'aur batao', 'innum sollu')],
  ['fail',   L("didn'?t work", 'did not work', 'still', 'not working', 'no change', 'same alarm', 'nahi hua', 'nahin hua', 'illa', 'innum varudhu', 'abhi bhi')],
  ['next',   L('next', 'continue', 'done', 'finished', 'go on', 'agla', 'aage', 'ho gaya', 'adutha', 'mudinjathu', 'mudinchathu')],
  ['stop',   L('stop', 'cancel', 'never mind', 'ruko', 'bas', 'nillu')],
];
const YES = /^\W*(yes|yeah|yep|yup|sure|correct|confirm(ed)?|submit( it)?|go ahead|do it|haan|ha|han|aam|aama|aamam|sari|seri|theek hai|thik hai)\W*(please|pannunga|karo)?\W*$/i;
const NO = /\b(no|nope|cancel|stop|don'?t|do not|nahi|nahin|illa|illai|venam|mat|wait|hold on)\b/i;
const HEDGE = /\b(maybe|i think|not sure|um+|hmm+|but|actually|except|change|instead|wait|hold on|let me|probably|might)\b/i;
export const isExplicitYes = t => { t = (t || '').trim(); return !!t && !NO.test(t) && !HEDGE.test(t) && YES.test(t); };
const ALARM = /\bE[\s-]?(\d{3})(?:-(\d))?\b/i;
const WANT_STEPS = L('walk me through', 'steps', 'step by step', 'guide me', 'start', 'procedure', 'how do i fix', 'fix it', 'yes', 'haan', 'aama', 'sari');
const WANT_WO = L('work order', 'raise a ticket', 'raise a wo', 'log (?:a )?fault', 'log it', 'ticket', 'complaint');
const PRIORITY = /\b(critical|high|medium|low|urgent)\b/i;
const DIG = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine'];
const spell = c => c.toUpperCase().split('-').map(p => /^\d+$/.test(p) ? p.split('').map(d => DIG[+d]).join(' ') : p.split('').join(' ')).join(' dash ').replace(/^E dash /, 'E ');
const uuid = () => (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '_') : Math.random().toString(36).slice(2) + Date.now().toString(36)).padEnd(20, 'x');

// ---------- storage: IndexedDB with an in-memory fallback (private modes) ----------
export function openStore(name = 'plant-helper') {
  const mem = { bundle: null, queue: [] };
  let dbp = null;
  const db = () => dbp || (dbp = new Promise((res, rej) => {
    if (typeof indexedDB === 'undefined') return rej(new Error('no idb'));
    const r = indexedDB.open(name, 1);
    r.onupgradeneeded = () => { r.result.createObjectStore('kv'); };
    r.onsuccess = () => res(r.result); r.onerror = () => rej(r.error);
  }));
  const tx = async (mode, fn) => { const d = await db(); return new Promise((res, rej) => { const t = d.transaction('kv', mode); const out = fn(t.objectStore('kv')); t.oncomplete = () => res(out && out.result); t.onerror = () => rej(t.error); }); };
  const get = async k => { try { return await tx('readonly', s => s.get(k)); } catch (e) { return mem[k]; } };
  const put = async (k, v) => { mem[k] = v; try { await tx('readwrite', s => s.put(v, k)); } catch (e) {} };
  return {
    async bundle() { return (await get('bundle')) || null; },
    async setBundle(b) { await put('bundle', b); },                          // replaced whole, never merged
    async queue() { return (await get('queue')) || []; },
    async setQueue(q) { await put('queue', q); },
  };
}

export async function refreshBundle({ base, token, store, fetchFn = fetch, cache = (typeof caches !== 'undefined' ? caches : null) }) {
  const r = await fetchFn(base + '/offline/bundle', { headers: { authorization: 'Bearer ' + token } });
  if (!r.ok) throw new Error('bundle ' + r.status);
  const b = await r.json(), cur = await store.bundle();
  if (cur && cur.version === b.version) return { changed: false, bundle: cur };
  await store.setBundle(b);
  if (cache) { try { const c = await cache.open('figures-v1'); for (const id of b.figures) { try { await c.add(base + '/figures/' + id); } catch (e) {} }
    for (const k of await c.keys()) { const id = k.url.split('/figures/')[1]; if (id && !b.figures.includes(id)) await c.delete(k); } } catch (e) {} }   // withdrawn figures leave too
  return { changed: true, bundle: b };
}

// ---------- local runner: a faithful port of runner.py's gate and navigation ----------
export class LocalRunner {
  constructor(proc) { this.p = proc; this.n = 0; this.done = new Set(); this.trail = []; this.ended = false; this.pending = null; }
  step(n) { return this.p.steps.find(s => s.n === n); }
  unmet(n) { return (this.p.preconditions || []).find(c => c.kind === 'loto' && (c.before_step ?? 1) <= n && !this.done.has(c.ref)) || null; }
  serve(n, prefix = '') {
    const gate = this.unmet(n);
    if (gate) { this.pending = n; return { speak: `Before this step the machine must be locked out and tagged, under ${gate.ref.replace(/-/g, ' ')}. Is it locked out? Say yes when it is.`, gate }; }
    const s = this.step(n); this.n = n; this.pending = null; this.trail.push(n);
    const b = { speak: `${prefix} Step ${n}. ${s.speak_as}`.trim(), step: { n, total: this.p.steps.length, instruction: s.instruction, safety: s.safety, figure_id: s.figure_id, source: s.source } };
    if (s.action && s.action.kind === 'work_order') { b.offer = { priority: s.action.priority, fault: this.p.title }; b.speak += ' Shall I raise that work order?'; }
    return b;
  }
  start() { this.pending = null; return this.serve(1); }
  next() { if (this.ended) return { speak: 'That walkthrough is finished.', ended: true }; if (this.n === 0 || this.pending) return this.serve(this.pending || 1);
           if (this.n >= this.p.steps.length) return this.finish(); return this.serve(this.n + 1); }
  repeat() { if (!this.n) return { speak: 'We have not started yet.' }; const s = this.step(this.n);
             return { speak: `Step ${this.n}. ${s.speak_as}`, step: { n: this.n, total: this.p.steps.length, instruction: s.instruction, safety: s.safety, figure_id: s.figure_id, source: s.source } }; }
  more() { if (!this.n) return { speak: 'We have not started yet.' }; return { speak: this.step(this.n).speak_more || 'That is everything for this step.' }; }
  back() { if (this.trail.length < 2) return { speak: this.n ? 'You are at the first step.' : 'We have not started yet.' };
           this.trail.pop(); const prev = this.trail.pop(); return this.serve(prev); }
  failed() { if (!this.n) return { speak: 'We have not started yet.' }; const of = this.step(this.n).on_fail;
             if (of && of.escalate) return this.escalate('That points to a fault we should not repair here.');
             if (of && of.goto) return this.serve(of.goto, 'Understood.');
             if (this.n >= this.p.steps.length) return this.escalate('The steps are used up.'); return this.serve(this.n + 1, 'Okay, next.'); }
  lockoutConfirmed(ref) { (ref ? [ref] : (this.p.preconditions || []).filter(c => c.kind === 'loto').map(c => c.ref)).forEach(r => this.done.add(r)); return this.serve(this.pending || 1); }
  escalate(why) { this.ended = true; const crit = /critical/i.test(this.p.on_failure || ''), prio = crit ? 'critical' : 'high';
                  return { speak: `${why} Stop work and make the machine safe. Shall I raise a work order, priority ${prio}?`, offer: { priority: prio, fault: this.p.title }, ended: true, reason: 'escalate' }; }
  finish() { this.ended = true; const last = this.step(this.p.steps.length);
             if (last.action && last.action.kind === 'work_order') return this.escalate('That was the last step.');
             return { speak: 'That was the last step.' + (this.p.on_success ? ' If it is fixed: ' + this.p.on_success : ''), ended: true, reason: 'complete' }; }
}

// ---------- the offline conversation: the same gate rules, no cloud ----------
export class OfflineSession {
  constructor({ bundle, store, machine = null, now = () => Date.now() / 1000 }) {
    this.bundle = bundle; this.store = store; this.machine = machine; this.now = now;
    this.runner = null; this.pending = null; this.turn = 0; this.offered = null; this.lastAlarm = null; this.told = false;
  }
  model() { const m = /^(CNC|HMC|CMP|CNV)-/i.exec(this.machine || ''); return m ? MODEL_OF[m[1].toUpperCase()] : null; }
  procsFor(code) {
    const ids = (this.bundle.codes[code] || []); let ps = ids.map(i => this.bundle.procedures.find(p => p.id === i)).filter(Boolean);
    const m = this.model(); if (m) ps = ps.filter(p => (p.applies_to_models || []).includes(m));      // never another machine's procedure
    return ps;
  }
  _say(text, extra = {}) { return { events: [{ type: 'caption', text, whose: 'agent', partial: false }, ...(extra.events || [])], ...extra }; }
  firstTurnNote() { if (this.told) return ''; this.told = true; return 'I am offline. I can still walk you through the procedures saved on this device. '; }   // said once
  async utterance(text) {
    this.turn++; const ev = [{ type: 'caption', text, whose: 'worker', partial: false }];
    const out = async (r) => { const note = this.firstTurnNote(); const sp = note + (r.speak || ''); ev.push({ type: 'caption', text: sp, whose: 'agent', partial: false, verbatim: true });
      if (r.step) ev.push({ type: 'step', n: r.step.n, total: r.step.total }); if (r.step && r.step.figure_id) ev.push({ type: 'figure', figure_id: r.step.figure_id, asset: '/figures/' + r.step.figure_id, caption: '' });
      if (r.gate) ev.push({ type: 'confirm_required', draft_token: 'local', kind: 'safety_gate', rule: { doc: r.gate.ref } });
      ev.push({ type: 'state', state: (r.gate || this.pending) ? 'confirming' : 'speaking', reason: r.gate ? 'safety_gate' : 'offline' }); return { events: ev, queued: r.queued }; };
    // 1. a gate or draft waits on this turn: read-back was delivered on a previous turn, so any turn after it may answer
    if (this.pending) {
      const pd = this.pending;
      if (this.turn <= pd.turn) return out({ speak: 'Please answer the question first. Say yes or no.' });                 // same-turn rule
      if (isExplicitYes(text)) { this.pending = null;
        if (pd.kind === 'offer') return out(this._draftFields(pd.fields));                // the offer is not consent: read the fields back first
        return out(await this._confirmed(pd)); }
      if (NO.test(text)) { this.pending = null; if (pd.kind !== 'loto') return out({ speak: 'Okay, I have not raised it.' });
                           return out({ speak: 'Okay. I will not continue until the machine is locked out and tagged.' }); }
      return out({ speak: pd.kind === 'loto' ? 'I need a clear yes that it is locked out and tagged.' : 'I need a clear yes or no.' });
    }
    if (this.runner && !this.runner.ended) { const c = CMD.find(([, rx]) => rx.test(text)); if (c) return out(this._run(c[0])); }
    if (WANT_WO.test(text)) return out(this._draft(text));
    const m = ALARM.exec(text);
    if (m) { const code = ('E-' + m[1] + (m[2] ? '-' + m[2] : '')).toUpperCase(); const ps = this.procsFor(code);
             if (ps.length) { this.lastAlarm = code; this.offered = ps[0];
                              return out({ speak: `${spell(code)}. I have a procedure for that: ${ps[0].title}. Shall I walk you through it?` }); }
             this.pending = { kind: 'offer', turn: this.turn, fields: { machine: this.machine || 'unknown', fault: `${code} not saved on device`, priority: 'medium' } };
             return out({ speak: `I do not have ${spell(code)} saved on this device. Shall I raise a work order so a technician can look at it?` }); }
    if (this.offered && WANT_STEPS.test(text)) { this.runner = new LocalRunner(this.offered); this.offered = null; return out(this._beat(this.runner.start())); }
    return out({ speak: 'I can only answer from saved procedures while offline. Give me an alarm code, or say work order.' });
  }
  _run(cmd) { if (cmd === 'stop') { this.runner = null; return { speak: 'Okay, I have stopped. Tell me when you want to continue.' }; }
              return this._beat({ next: () => this.runner.next(), repeat: () => this.runner.repeat(), back: () => this.runner.back(), fail: () => this.runner.failed(), more: () => this.runner.more() }[cmd]()); }
  _beat(b) {
    if (b.gate) { this.pending = { kind: 'loto', turn: this.turn, ref: b.gate.ref, procedure_id: this.runner.p.id, before_step: b.gate.before_step }; return b; }
    if (b.offer) { this.pending = { kind: 'offer', turn: this.turn, fields: { machine: this.machine || 'unknown', fault: `${this.lastAlarm || ''} ${b.offer.fault}`.trim(), priority: b.offer.priority } }; }
    return b;
  }
  _draft(text) {
    const pr = PRIORITY.exec(text); let p = pr ? pr[1].toLowerCase() : 'medium'; if (p === 'urgent') p = 'high';
    return this._draftFields({ machine: this.machine || 'unknown', fault: ((this.lastAlarm ? this.lastAlarm + ' ' : '') + text.replace(/\s+/g, ' ')).slice(0, 160), priority: p });
  }
  _draftFields(fields) {
    this.pending = { kind: 'work_order', turn: this.turn, fields };
    return { speak: `I will raise a work order. Machine: ${fields.machine}. Fault: ${fields.fault}. Priority: ${fields.priority}. Shall I submit it? Say yes or no.` };
  }
  async _confirmed(pd) {
    const token = uuid(), at = this.now();
    if (pd.kind === 'loto') {
      await this._enqueue({ token, kind: 'loto', confirmed_at: at, fields: { ref: pd.ref, procedure_id: pd.procedure_id, before_step: pd.before_step } });
      return this._beat(this.runner.lockoutConfirmed(pd.ref));
    }
    await this._enqueue({ token, kind: 'work_order', confirmed_at: at, fields: pd.fields });
    return { speak: 'Saved. I will send it as soon as I am back online.', queued: token };
  }
  async _enqueue(item) { const q = await this.store.queue(); q.push(item); await this.store.setQueue(q); }
}

// ---------- the queue: flush on reconnect, delete only on the server's acknowledgement ----------
export async function flushQueue({ base, token, store, fetchFn = fetch }) {
  const q = await store.queue(); if (!q.length) return { sent: 0, left: 0 };
  let r; try { r = await fetchFn(base + '/offline/sync', { method: 'POST', headers: { authorization: 'Bearer ' + token, 'content-type': 'application/json' }, body: JSON.stringify({ items: q }) }); }
  catch (e) { return { sent: 0, left: q.length, error: 'offline' }; }
  if (!r.ok) return { sent: 0, left: q.length, error: r.status };
  const res = (await r.json()).results, done = new Set(res.filter(x => x.ok || ['bad_item', 'bad_fields', 'token_in_use'].includes(x.reason)).map(x => x.token));   // permanent refusals must not retry forever
  await store.setQueue(q.filter(i => !done.has(i.token)));
  return { sent: res.filter(x => x.ok).length, left: q.length - done.size, results: res };
}
