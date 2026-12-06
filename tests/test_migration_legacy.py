# -*- coding: utf-8 -*-
"""旧版 facts 表迁移：缺 provenance/新列时 Store 打开后应补齐且保留数据。"""
import os
import pathlib
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from memgrow_core.store import Store


def main():
    d = tempfile.mkdtemp(prefix="cf_mig_")
    path = os.path.join(d, "legacy.db")
    c = sqlite3.connect(path)
    c.execute("""CREATE TABLE facts(
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, kind TEXT DEFAULT 'fact',
        scope TEXT DEFAULT '', source TEXT DEFAULT '', ts REAL NOT NULL,
        w REAL DEFAULT 1.0, hits INTEGER DEFAULT 0, pinned INTEGER DEFAULT 0,
        stale INTEGER DEFAULT 0, last_hit REAL DEFAULT 0)""")
    c.execute("INSERT INTO facts(id,text,ts,w) VALUES(1,'旧库事实',1000,1.0)")
    c.commit(); c.close()
    s = Store(path)
    cols = {r[1] for r in s.conn.execute("PRAGMA table_info(facts)")}
    need = {"uid", "short", "umo", "valid_until", "sensitive", "event_day",
            "conf", "archived", "speaker", "quote", "turn_id", "verified"}
    missing = need - cols
    row = s.conn.execute("SELECT id,text,short FROM facts WHERE id=1").fetchone()
    print("missing:", sorted(missing))
    print("row:", tuple(row) if row else None)
    ok = not missing and row and row[1] == "旧库事实" and row[2]
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
