"""Rewrite the Windows file paths stored in plant.db (manual PDFs, figure images) to their places inside the container."""
import sqlite3, sys
DB = sys.argv[1] if len(sys.argv) > 1 else "/app/plant_data/plant.db"
BS = chr(92)
MAP = [("D:/build with gemini/input/", "/app/input/"), ("D:/mistri/manuals_extra/", "/app/manuals_extra/"),
       ("D:/mistri/plant_data/", "/app/plant_data/"), ("D:/build with gemini/", "/app/")]
c = sqlite3.connect(DB); n = 0
for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
    cols = [r[1] for r in c.execute(f'PRAGMA table_info("{t}")')]
    for col in cols:
        for rowid, v in c.execute(f'SELECT rowid, "{col}" FROM "{t}" WHERE typeof("{col}")=\'text\' AND "{col}" LIKE \'D:%\'').fetchall():
            w = v.replace(BS, "/")
            for old, new in MAP:
                if w.lower().startswith(old.lower()): w = new + w[len(old):]; break
            else: continue
            c.execute(f'UPDATE "{t}" SET "{col}"=? WHERE rowid=?', (w, rowid)); n += 1
c.commit(); c.close(); print("paths rewritten:", n)
