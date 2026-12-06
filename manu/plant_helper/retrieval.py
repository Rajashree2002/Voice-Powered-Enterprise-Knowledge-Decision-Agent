"""Tier two: lexical retrieval over chunks (BM25), plus the language bridge.

The repository's dense+BM25+RRF+rerank pipeline slots in behind `Retriever.search`; this lexical
tier stands alone so the app runs and tests without a vector store.
"""
import re, math
from rank_bm25 import BM25Okapi
from .db import DB, uj
from . import identifiers

TOK = re.compile(r"[a-z0-9][a-z0-9\-\.]*")
STOP = set("the a an of to in on is are was it and or for with at by from this that be as if when what how my i me".split())

def tok(s): return [t for t in TOK.findall(s.lower()) if t not in STOP]

class Retriever:
    MIN_SCORE = 2.0
    def __init__(self, db: DB):
        self.db = db
        self.rows = db.q("SELECT c.*, d.status AS dstatus FROM chunk c JOIN document d ON d.doc_id=c.doc_id AND d.version=c.doc_version WHERE d.status='approved'")
        self.bm = BM25Okapi([tok(r["section"] + " " + r["text"]) for r in self.rows]) if self.rows else None

    def search(self, query_en: str, k=3):
        if not self.bm: return []
        q = tok(query_en)
        if not q: return []
        sc = self.bm.get_scores(q)
        order = sorted(range(len(sc)), key=lambda i: -sc[i])[:k]
        hits = []
        for i in order:
            r0 = self.rows[i]
            live = self.db.one("SELECT 1 x FROM document WHERE doc_id=? AND version=? AND status='approved'", r0["doc_id"], r0["doc_version"])
            if sc[i] >= self.MIN_SCORE and live:       # re-checked per query: retirement is immediate
                r = dict(r0); r["score"] = float(sc[i]); r["bbox"] = uj(r["bbox"]); hits.append(r)
        return hits

# ---------------- language bridge ----------------
PH = "ZQ{}ZQ"

def protect(text: str):
    """Mask identifiers so a translator cannot transliterate them. Returns (masked, mapping)."""
    spans = []
    for rx in (identifiers.ALARM, identifiers.DOCID, identifiers.PART, identifiers.MODEL, identifiers.ASSET):
        for m in rx.finditer(text): spans.append((m.start(), m.end(), m.group(0)))
    spans.sort(); merged = []
    for s in spans:
        if merged and s[0] < merged[-1][1]: continue
        merged.append(s)
    out, mp, last = [], {}, 0
    for n, (a, b, raw) in enumerate(merged):
        out.append(text[last:a]); tag = PH.format(n); out.append(tag); mp[tag] = raw; last = b
    out.append(text[last:])
    return "".join(out), mp

def restore(text: str, mp: dict):
    for tag, raw in mp.items(): text = text.replace(tag, raw)
    missing = [raw for tag, raw in mp.items() if raw not in text]
    return text, missing

class Bridge:
    """Restate the worker's utterance in English for retrieval, codes verbatim.
    `translate` is the Gemini call; the default is identity (utterance already English)."""
    def __init__(self, translate=None): self.translate = translate or (lambda s: s)
    def to_english(self, text: str) -> str:
        masked, mp = protect(text)
        out = self.translate(masked)
        out, missing = restore(out, mp)
        if missing:        # translator dropped a code: append it rather than lose it
            out += " " + " ".join(missing)
        return out
