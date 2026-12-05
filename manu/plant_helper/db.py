"""SQLite store. One file, no server; swap for Postgres by keeping these tables."""
import json, sqlite3, threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS document(
  doc_id TEXT, version TEXT, title TEXT, path TEXT, pages INT,
  status TEXT DEFAULT 'approved', sample_marking TEXT, PRIMARY KEY(doc_id, version));
CREATE TABLE IF NOT EXISTS identifier(
  key TEXT, kind TEXT, model_scope TEXT, procedure_id TEXT, summary TEXT,
  doc_id TEXT, page INT, bbox TEXT, extra TEXT, doc_version TEXT);
CREATE INDEX IF NOT EXISTS ix_identifier_key ON identifier(key COLLATE NOCASE);
CREATE TABLE IF NOT EXISTS procedure(
  id TEXT PRIMARY KEY, doc_id TEXT, doc_version TEXT, section_ref TEXT, title TEXT,
  applies_to_models TEXT, applies_to_codes TEXT, preconditions TEXT, steps TEXT,
  on_success TEXT, on_failure TEXT, source TEXT, status TEXT DEFAULT 'needs_review');
CREATE TABLE IF NOT EXISTS finding(
  procedure_id TEXT, doc_id TEXT, severity TEXT, rule TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS figure(
  id TEXT PRIMARY KEY, doc_id TEXT, page INT, bbox TEXT, kind TEXT, caption TEXT,
  asset_svg TEXT, asset_png TEXT, anchors TEXT, content TEXT, overridden INT DEFAULT 0, step_ref TEXT, region_kind_auto TEXT, doc_version TEXT);
CREATE TABLE IF NOT EXISTS chunk(
  id INTEGER PRIMARY KEY AUTOINCREMENT, doc_id TEXT, doc_version TEXT, page INT,
  bbox TEXT, section TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS draft(
  token TEXT PRIMARY KEY, session_id TEXT, worker TEXT, kind TEXT, fields TEXT,
  readback TEXT, status TEXT, created REAL, spoken_turn INT);
CREATE TABLE IF NOT EXISTS work_order(
  draft_token TEXT PRIMARY KEY, order_id TEXT, kind TEXT, fields TEXT, created REAL);
CREATE TABLE IF NOT EXISTS app_user(
  user_id TEXT PRIMARY KEY, name TEXT, role TEXT, work_area TEXT, pw_hash TEXT, active INT DEFAULT 1, kind TEXT DEFAULT 'console');
CREATE TABLE IF NOT EXISTS review_flag(
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, by_user TEXT, note TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, session_id TEXT, worker TEXT,
  event TEXT, detail TEXT, procedure_id TEXT, step INT);
"""

_lock = threading.RLock()

class DB:
    def __init__(self, path=":memory:"):
        self.path = str(path)
        self.c = sqlite3.connect(self.path, check_same_thread=False)
        self.c.row_factory = sqlite3.Row
        self.c.executescript(SCHEMA)
        self.c.executescript("""
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'audit is append-only'); END;""")

    def q(self, sql, *a):
        with _lock:
            return [dict(r) for r in self.c.execute(sql, a).fetchall()]

    def one(self, sql, *a):
        r = self.q(sql, *a)
        return r[0] if r else None

    def x(self, sql, *a):
        with _lock:
            cur = self.c.execute(sql, a)
            self.c.commit()
            return cur

def j(v): return json.dumps(v, ensure_ascii=False)
def uj(v): return json.loads(v) if isinstance(v, str) else v
