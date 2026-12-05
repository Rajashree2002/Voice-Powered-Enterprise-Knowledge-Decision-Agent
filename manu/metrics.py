"""Session measurements for the pilot report: latency, languages, outcomes, tokens and cost per resolved query.

The worker page posts one record per voice session (it updates as the session goes on). Both servers read the same table:
the app server stores records, the console summarises and exports them. Prices are optional: set LIVE_PRICE_IN_PER_M and
LIVE_PRICE_OUT_PER_M (US dollars per million tokens, from your Gemini price sheet) in .env to get a cost; nothing is guessed."""
import csv, io, json, os, statistics, time

RESOLVED = {"answered", "ticket", "purchase_request", "fix_note", "shown_on_screen"}

def ensure(db):
    db.x("""CREATE TABLE IF NOT EXISTS voice_metric(sid TEXT PRIMARY KEY, started REAL, ended REAL, machine TEXT, data TEXT, updated REAL)""")

def save(db, rec: dict):
    ensure(db)
    sid = str(rec.get("sid", ""))[:80]
    if not sid: raise ValueError("sid required")
    keep = dict(turns=list(rec.get("turns") or [])[:500], outcomes=list(rec.get("outcomes") or [])[:500], tokens=rec.get("tokens") or {})
    started = float(rec.get("started") or 0) / 1000.0
    db.x("""INSERT INTO voice_metric(sid,started,ended,machine,data,updated) VALUES(?,?,?,?,?,?)
            ON CONFLICT(sid) DO UPDATE SET ended=excluded.ended, machine=excluded.machine, data=excluded.data, updated=excluded.updated""",
         sid, started, float(rec.get("ended") or 0) / 1000.0, str(rec.get("machine") or "")[:40], json.dumps(keep, ensure_ascii=False), time.time())

def _rows(db, since=0.0):
    ensure(db)
    out = []
    for r in db.q("SELECT * FROM voice_metric WHERE started>=? ORDER BY started", since):
        d = json.loads(r["data"] or "{}"); d.update(sid=r["sid"], started=r["started"], ended=r["ended"], machine=r["machine"]); out.append(d)
    return out

def _pct(xs, p):
    xs = sorted(x for x in xs if x is not None)
    if not xs: return None
    return xs[min(len(xs) - 1, max(0, round(p / 100 * (len(xs) - 1))))]

def _price():
    try: pin, pout = float(os.environ.get("LIVE_PRICE_IN_PER_M", "")), float(os.environ.get("LIVE_PRICE_OUT_PER_M", ""))
    except ValueError: return None
    return pin, pout

def summary(db, since=0.0) -> dict:
    S = _rows(db, since)
    turns = [t for s in S for t in s.get("turns", [])]
    spoken = [t for t in turns if not t.get("typed")]
    langs = {}
    for t in turns:
        if t.get("lang"): langs[t["lang"]] = langs.get(t["lang"], 0) + 1
    kinds = {}
    for s in S:
        for o in s.get("outcomes", []): kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
    resolved = [s for s in S if any(o["kind"] in RESOLVED for o in s.get("outcomes", []))]
    to_outcome = [min(o["afterMs"] for o in s["outcomes"] if o["kind"] in RESOLVED) for s in resolved]
    tok_in = sum((s.get("tokens") or {}).get("prompt", 0) for s in S); tok_out = sum((s.get("tokens") or {}).get("response", 0) for s in S)
    price = _price(); cost = (tok_in * price[0] + tok_out * price[1]) / 1e6 if price else None
    return dict(
        sessions=len(S), turns=len(turns), spoken_turns=len(spoken),
        first_audio_ms=dict(p50=_pct([t.get("firstAudioMs") for t in spoken], 50), p95=_pct([t.get("firstAudioMs") for t in spoken], 95)),
        first_audio_ms_typed=dict(p50=_pct([t.get("firstAudioMs") for t in turns if t.get("typed")], 50)),
        lookup_ms=dict(p50=_pct([t.get("lookupMs") for t in turns if t.get("tools")], 50), p95=_pct([t.get("lookupMs") for t in turns if t.get("tools")], 95)),
        languages=langs, outcomes=kinds,
        resolved_sessions=len(resolved), completion_rate=(len(resolved) / len(S)) if S else None,
        time_to_outcome_s_p50=(statistics.median(to_outcome) / 1000.0) if to_outcome else None,
        tokens=dict(prompt=tok_in, response=tok_out),
        cost_usd=cost, cost_per_resolved_usd=(cost / len(resolved)) if (cost is not None and resolved) else None,
        prices_set=bool(price))

def export_csv(db, since=0.0) -> str:
    buf = io.StringIO(); w = csv.writer(buf)
    w.writerow(["session", "machine", "turn_at", "language", "typed", "worker_said", "first_audio_ms", "lookup_ms", "tools", "session_outcomes"])
    for s in _rows(db, since):
        outs = "; ".join(f"{o['kind']}{(' ' + str(o.get('detail'))) if o.get('detail') else ''}" for o in s.get("outcomes", []))
        for t in s.get("turns", []):
            w.writerow([s["sid"], s.get("machine", ""), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime((t.get("at") or 0) / 1000)), t.get("lang", ""),
                        "yes" if t.get("typed") else "no", t.get("heard", ""), t.get("firstAudioMs", ""), t.get("lookupMs", ""), " ".join(t.get("tools", [])), outs])
    return buf.getvalue()

def export_json(db, since=0.0) -> list:
    return _rows(db, since)
