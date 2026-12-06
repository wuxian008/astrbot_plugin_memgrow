# -*- coding: utf-8 -*-
"""SQLite 存储：事实 / 日记节点 / 人格版本 / 元数据。"""

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import zipfile

from .base import _err, _short_text, _norm_text


class Store:
    """SQLite 存储：事实 / 日记节点 / 人格版本 / 元数据。"""

    @staticmethod
    def _like(kw: str) -> str:
        """把关键词变成「字面量」LIKE 模式：转义 % _ \\，用户输入不会被当通配符。"""
        k = str(kw or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"%{k}%"

    SCHEMA = """
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS facts(
            id INTEGER PRIMARY KEY,
            text TEXT NOT NULL,
            kind TEXT DEFAULT 'fact',
            scope TEXT DEFAULT '',
            source TEXT DEFAULT '',
            ts REAL NOT NULL,
            w REAL DEFAULT 1.0,
            hits INTEGER DEFAULT 0,
            pinned INTEGER DEFAULT 0,
            stale INTEGER DEFAULT 0,
            last_hit REAL DEFAULT 0,
            uid TEXT DEFAULT '',
            short TEXT DEFAULT '',
            umo TEXT DEFAULT '',
            valid_until REAL DEFAULT 0,
            key TEXT UNIQUE,
            event_day TEXT DEFAULT '',
            conf REAL DEFAULT 1.0,
            speaker TEXT DEFAULT '',
            quote TEXT DEFAULT '',
            turn_id TEXT DEFAULT '',
            verified INTEGER DEFAULT 0,
            archived INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS episodes(
            id INTEGER PRIMARY KEY,
            day TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT '',
            summary TEXT DEFAULT '',
            data TEXT DEFAULT '',
            ts REAL NOT NULL,
            UNIQUE(day, scope)
        );
        CREATE TABLE IF NOT EXISTS persona(
            id INTEGER PRIMARY KEY,
            patch TEXT DEFAULT '',
            fields TEXT DEFAULT '{}',
            reason TEXT DEFAULT '',
            ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS fact_vec(
            fact_id INTEGER PRIMARY KEY,
            dim INTEGER DEFAULT 0,
            vec TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS memory_review(
            id INTEGER PRIMARY KEY,
            kind TEXT NOT NULL,
            ids TEXT DEFAULT '[]',
            text TEXT DEFAULT '',
            reason TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            created_at REAL,
            decided_at REAL
        );
        CREATE TABLE IF NOT EXISTS profiles(
            uid TEXT PRIMARY KEY,
            name TEXT DEFAULT '',
            aliases TEXT DEFAULT '',
            relation TEXT DEFAULT '',
            note TEXT DEFAULT '',
            updated REAL,
            closeness REAL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS fact_snapshots(
            id INTEGER PRIMARY KEY,
            day TEXT UNIQUE,
            data TEXT DEFAULT '',
            ts REAL NOT NULL,
            n INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS fact_links(
            a INTEGER NOT NULL,
            b INTEGER NOT NULL,
            w REAL DEFAULT 0,
            PRIMARY KEY(a, b)
        );
        CREATE TABLE IF NOT EXISTS fact_tags(
            fact_id INTEGER NOT NULL,
            tag TEXT NOT NULL,
            PRIMARY KEY(fact_id, tag)
        );
        CREATE TABLE IF NOT EXISTS fact_history(
            id INTEGER PRIMARY KEY,
            text TEXT,
            kind TEXT,
            scope TEXT,
            uid TEXT,
            reason TEXT,
            ts REAL
        );
        CREATE TABLE IF NOT EXISTS self_mem(
            id INTEGER PRIMARY KEY,
            layer TEXT NOT NULL DEFAULT 'current',
            text TEXT NOT NULL,
            ts REAL NOT NULL,
            updated REAL DEFAULT 0,
            pinned INTEGER DEFAULT 0,
            active INTEGER DEFAULT 1,
            key TEXT UNIQUE
        );
        CREATE TABLE IF NOT EXISTS self_history(
            id INTEGER PRIMARY KEY,
            sid INTEGER DEFAULT 0,
            layer TEXT NOT NULL DEFAULT 'core',
            text TEXT DEFAULT '',
            pinned INTEGER DEFAULT 0,
            op TEXT DEFAULT 'edit',
            reason TEXT DEFAULT '',
            ts REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE INDEX IF NOT EXISTS idx_facts_event_day ON facts(event_day);
        CREATE INDEX IF NOT EXISTS idx_facts_uid ON facts(uid);
        CREATE INDEX IF NOT EXISTS idx_facts_archived ON facts(archived);
        CREATE INDEX IF NOT EXISTS idx_facts_active ON facts(archived, stale);
        CREATE INDEX IF NOT EXISTS idx_facts_ts ON facts(ts);
        CREATE INDEX IF NOT EXISTS idx_links_a ON fact_links(a);
        CREATE INDEX IF NOT EXISTS idx_links_b ON fact_links(b);
        CREATE INDEX IF NOT EXISTS idx_reviews_status ON memory_review(status);
        CREATE INDEX IF NOT EXISTS idx_tags_tag ON fact_tags(tag);
        CREATE INDEX IF NOT EXISTS idx_self_layer ON self_mem(layer, active);
        CREATE INDEX IF NOT EXISTS idx_self_hist_ts ON self_history(ts);
    """


    def _pre_migrate_facts_columns(self):
        """在 executescript 建索引前，给旧 facts 表补齐新列。"""
        try:
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(facts)")}
            if not cols:
                return
            add = (
                ("uid", "TEXT DEFAULT ''"),
                ("short", "TEXT DEFAULT ''"),
                ("umo", "TEXT DEFAULT ''"),
                ("valid_until", "REAL DEFAULT 0"),
                ("sensitive", "INTEGER DEFAULT 0"),
                ("event_day", "TEXT DEFAULT ''"),
                ("conf", "REAL DEFAULT 1.0"),
                ("speaker", "TEXT DEFAULT ''"),
                ("quote", "TEXT DEFAULT ''"),
                ("turn_id", "TEXT DEFAULT ''"),
                ("verified", "INTEGER DEFAULT 0"),
                ("archived", "INTEGER DEFAULT 0"),
            )
            for name, typ in add:
                if name not in cols:
                    self.conn.execute(f"ALTER TABLE facts ADD COLUMN {name} {typ}")
            self.conn.commit()
        except Exception as e:
            _err.hit("store.pre_migrate", e, warn=True)

    def __init__(self, path: str):
        self.path = path
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
        except Exception as e:
            _err.hit("store.__init__", e, warn=True)
            pass
        self.conn = sqlite3.connect(path, timeout=10.0, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        try:
            self.conn.execute("PRAGMA busy_timeout=5000")
        except Exception as e:
            _err.hit("store.__init__", e, warn=True)
            pass
        self.vec_gen = 0
        self.fts_ok = False
        # 旧库可能缺新列；必须先补列再建索引，否则 CREATE INDEX event_day 会直接失败
        self._pre_migrate_facts_columns()
        self.conn.executescript(self.SCHEMA)
        self.conn.commit()
        try:
            cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(facts)")}
            if "uid" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN uid TEXT DEFAULT ''")
                self.conn.commit()
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(facts)")}
            if "short" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN short TEXT DEFAULT ''")
                self.conn.commit()
            if "valid_until" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN valid_until REAL DEFAULT 0")
                self.conn.commit()
            if "umo" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN umo TEXT DEFAULT ''")
                self.conn.commit()
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(facts)")}
            if "sensitive" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN sensitive INTEGER DEFAULT 0")
                self.conn.commit()
            if "event_day" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN event_day TEXT DEFAULT ''")
                self.conn.commit()
            if "conf" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN conf REAL DEFAULT 1.0")
                self.conn.commit()
            if "archived" not in cols:
                self.conn.execute("ALTER TABLE facts ADD COLUMN archived INTEGER DEFAULT 0")
                self.conn.commit()
            for _col, _typ in (("speaker", "TEXT DEFAULT ''"),
                               ("quote", "TEXT DEFAULT ''"),
                               ("turn_id", "TEXT DEFAULT ''"),
                               ("verified", "INTEGER DEFAULT 0")):
                cols = {r[1] for r in self.conn.execute("PRAGMA table_info(facts)")}
                if _col not in cols:
                    self.conn.execute(f"ALTER TABLE facts ADD COLUMN {_col} {_typ}")
                    self.conn.commit()
            pcols = {r[1] for r in self.conn.execute("PRAGMA table_info(profiles)")}
            if "closeness" not in pcols:
                self.conn.execute("ALTER TABLE profiles ADD COLUMN closeness REAL DEFAULT 0")
                self.conn.commit()
            scols = {r[1] for r in self.conn.execute("PRAGMA table_info(fact_snapshots)")}
            if "n" not in scols:
                self.conn.execute("ALTER TABLE fact_snapshots ADD COLUMN n INTEGER DEFAULT 0")
                self.conn.commit()
            rows = self.conn.execute(
                "SELECT id,text FROM facts WHERE short IS NULL OR short='' ").fetchall()
            for r in rows:
                self.conn.execute("UPDATE facts SET short=? WHERE id=?",
                                  (_short_text(r["text"]), r["id"]))
            if rows:
                self.conn.commit()
        except Exception as e:
            _err.hit("store.__init__", e, warn=True)
            pass
        try:
            self.set_meta("schema_version", 11)
        except Exception as e:
            _err.hit("store.__init__", e, warn=True)
            pass
        self.fts_ok = self._init_fts()

    # ---- FTS5 全文索引（可选，失败退回 bigram）----
    def _init_fts(self):
        """探测 FTS5 + trigram 是否可用；可用则建表并回填。"""
        try:
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts "
                "USING fts5(text, short, tokenize='trigram')")
            fts_n = self.conn.execute("SELECT count(*) FROM facts_fts").fetchone()[0]
            facts_n = self.conn.execute("SELECT count(*) FROM facts").fetchone()[0]
            if fts_n != facts_n:
                self._fts_rebuild()
            return True
        except Exception as e:
            _err.hit("store.fts_init", e, warn=True)
            return False

    def _fts_rebuild(self, conn=None):
        conn = conn if conn is not None else self.conn
        try:
            conn.execute("DELETE FROM facts_fts")
            conn.execute(
                "INSERT INTO facts_fts(rowid, text, short) "
                "SELECT id, text, short FROM facts")
            conn.commit()
        except Exception as e:
            _err.hit("store.fts_rebuild", e, warn=True)

    def _fts_upsert(self, fid, text, short):
        if not self.fts_ok:
            return
        try:
            self.conn.execute("DELETE FROM facts_fts WHERE rowid=?", (int(fid),))
            self.conn.execute(
                "INSERT INTO facts_fts(rowid, text, short) VALUES(?,?,?)",
                (int(fid), text or "", short or ""))
        except Exception as e:
            self._fts_fails = int(getattr(self, "_fts_fails", 0) or 0) + 1
            if self._fts_fails >= 3 and self.fts_ok:
                self.fts_ok = False
                _err.hit("store.fts_disabled", e, warn=True)
            _err.hit("store.fts_upsert", e, warn=False)

    def _fts_delete(self, fid):
        if not self.fts_ok:
            return
        try:
            self.conn.execute("DELETE FROM facts_fts WHERE rowid=?", (int(fid),))
        except Exception as e:
            _err.hit("store.fts_delete", e, warn=False)

    def fts_query(self, query, limit=40):
        """trigram 子串匹配：返回相关事实 id（按 bm25 排序）。"""
        if not self.fts_ok:
            return []
        q = self._fts_query_text(query)
        if not q:
            return []
        try:
            rows = self.conn.execute(
                "SELECT rowid, bm25(facts_fts) AS r FROM facts_fts "
                "WHERE facts_fts MATCH ? ORDER BY r LIMIT ?",
                (q, int(limit))).fetchall()
            return [int(x["rowid"]) for x in rows]
        except Exception as e:
            _err.hit("store.fts_query", e, warn=False)
            return []

    @staticmethod
    def _fts_query_text(query):
        text = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", str(query or "")).lower()
        grams = []
        for tok in text.split():
            if len(tok) < 3:
                continue
            for i in range(len(tok) - 2):
                g = tok[i:i + 3]
                if g not in grams:
                    grams.append(g)
                    if len(grams) >= 24:
                        return " OR ".join(grams)
        return " OR ".join(grams)

    # ---- facts ----
    # ---- 自我记忆（三层：core/current/story）----
    SELF_LAYERS = ("core", "current", "story", "dream")

    def self_add(self, layer: str, text: str, pinned: int = 0):
        layer = layer if layer in self.SELF_LAYERS else "current"
        text = (text or "").strip()
        if not text:
            return None
        key = hashlib.sha1((layer + "|" + _norm_text(text)).encode()).hexdigest()
        now = time.time()
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO self_mem(layer,text,ts,updated,pinned,active,key) "
            "VALUES(?,?,?,?,?,1,?)",
            (layer, text, now, now, 1 if (pinned or layer in ("core", "story")) else 0, key),
        )
        self.conn.commit()
        if cur.rowcount > 0:
            sid = cur.lastrowid
            if layer in ("core", "story"):
                self.self_history_add(sid, layer, text, 1 if (pinned or layer in ("core", "story")) else 0, "add")
            return sid
        # 重复：返回 None，让调用方知道“没有新增”
        return None

    def self_list(self, layer: str = "", include_inactive: bool = False):
        sql = "SELECT * FROM self_mem"
        args = []
        where = []
        if layer:
            where.append("layer=?")
            args.append(layer)
        if not include_inactive:
            where.append("active=1")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY pinned DESC, updated DESC, id DESC"
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def self_update(self, sid: int, text: str = None, pinned: int = None,
                    active: int = None):
        sets, args = [], []
        if text is not None:
            text = (text or "").strip()
            if not text:
                return False
            sets += ["text=?", "updated=?", "key=?"]
            args += [text, time.time(),
                     hashlib.sha1((text + "|" + str(time.time_ns())).encode()).hexdigest()]
        if pinned is not None:
            sets.append("pinned=?")
            args.append(1 if pinned else 0)
        if active is not None:
            sets.append("active=?")
            args.append(1 if active else 0)
        if not sets:
            return False
        args.append(int(sid))
        before = self.conn.execute("SELECT layer,text,pinned FROM self_mem WHERE id=?",
                                   (int(sid),)).fetchone()
        cur = self.conn.execute("UPDATE self_mem SET " + ", ".join(sets) + " WHERE id=?", args)
        self.conn.commit()
        if cur.rowcount > 0 and before and before["layer"] in ("core", "story"):
            row = self.conn.execute("SELECT layer,text,pinned FROM self_mem WHERE id=?",
                                    (int(sid),)).fetchone()
            if row:
                self.self_history_add(sid, row["layer"], row["text"], row["pinned"], "edit")
        return cur.rowcount > 0

    def self_delete(self, sid: int) -> bool:
        row = self.conn.execute("SELECT layer,text,pinned FROM self_mem WHERE id=?",
                                (int(sid),)).fetchone()
        cur = self.conn.execute("DELETE FROM self_mem WHERE id=?", (int(sid),))
        self.conn.commit()
        if cur.rowcount > 0 and row and row["layer"] in ("core", "story"):
            self.self_history_add(int(sid), row["layer"], row["text"],
                                  row["pinned"], "delete")
        return cur.rowcount > 0

    def self_history_add(self, sid: int, layer: str, text: str, pinned: int,
                         op: str, reason: str = ""):
        try:
            self.conn.execute(
                "INSERT INTO self_history(sid,layer,text,pinned,op,reason,ts) "
                "VALUES(?,?,?,?,?,?,?)",
                (int(sid or 0), layer, text or "", 1 if pinned else 0,
                 op or "edit", reason or "", time.time()))
            self.conn.execute(
                "DELETE FROM self_history WHERE id NOT IN "
                "(SELECT id FROM self_history ORDER BY id DESC LIMIT 200)")
            self.conn.commit()
        except Exception as e:
            _err.hit("self_history_add", e, warn=False)

    def self_history_list(self, limit: int = 20):
        try:
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM self_history ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limit or 20), 100)),)).fetchall()]
        except Exception:
            return []

    def self_get(self, sid: int):
        try:
            row = self.conn.execute("SELECT * FROM self_mem WHERE id=?",
                                    (int(sid),)).fetchone()
            return dict(row) if row else None
        except Exception:
            return None

    def self_rollback(self, hid: int) -> bool:
        """把某条 core/story 历史快照恢复成当前条目。"""
        try:
            h = self.conn.execute("SELECT * FROM self_history WHERE id=?",
                                  (int(hid),)).fetchone()
            if not h:
                return False
            layer = h["layer"] if h["layer"] in ("core", "story") else "core"
            text = str(h["text"] or "").strip()
            if not text:
                return False
            pinned = 1 if h["pinned"] else 0
            cur = self.conn.execute("SELECT id FROM self_mem WHERE id=?",
                                    (int(h["sid"] or 0),)).fetchone()
            now = time.time()
            if cur:
                self.conn.execute(
                    "UPDATE self_mem SET layer=?,text=?,pinned=?,active=1,updated=? WHERE id=?",
                    (layer, text, pinned, now, int(h["sid"])))
                sid = int(h["sid"])
            else:
                key = hashlib.sha1((layer + "|" + _norm_text(text) + "|rollback").encode()).hexdigest()
                cur2 = self.conn.execute(
                    "INSERT OR IGNORE INTO self_mem(layer,text,ts,updated,pinned,active,key) "
                    "VALUES(?,?,?,?,?,1,?)",
                    (layer, text, now, now, pinned, key))
                sid = int(cur2.lastrowid or 0)
                if not sid:
                    row2 = self.conn.execute("SELECT id FROM self_mem WHERE key=?", (key,)).fetchone()
                    sid = int(row2["id"]) if row2 else 0
            self.conn.commit()
            if sid:
                self.self_history_add(sid, layer, text, pinned, "rollback",
                                      f"from history #{hid}")
            return bool(sid)
        except Exception as e:
            _err.hit("self_rollback", e, warn=True)
            return False

    def self_trim(self, layer: str, keep: int) -> int:
        """只保留某层最近 keep 条非 pinned 记录，返回删除数。"""
        keep = int(keep or 0)
        if keep <= 0:
            return 0
        try:
            cur = self.conn.execute(
                "DELETE FROM self_mem WHERE id IN ("
                "SELECT id FROM self_mem WHERE layer=? AND pinned=0 "
                "ORDER BY updated DESC, id DESC LIMIT -1 OFFSET ?)",
                (layer, keep))
            self.conn.commit()
            return int(cur.rowcount or 0)
        except Exception as e:
            _err.hit("self_trim", e, warn=False)
            return 0

    def self_count(self, layer: str = "") -> int:
        if layer:
            row = self.conn.execute(
                "SELECT count(*) AS n FROM self_mem WHERE active=1 AND layer=?", (layer,)).fetchone()
        else:
            row = self.conn.execute(
                "SELECT count(*) AS n FROM self_mem WHERE active=1").fetchone()
        return int(row["n"] if row else 0)

    def facts(self, include_archived: bool = True):
        """默认返回全部；插件内存里只放非归档（include_archived=False）。"""
        sql = "SELECT * FROM facts"
        if not include_archived:
            sql += " WHERE archived=0"
        sql += " ORDER BY id"
        return [dict(r) for r in self.conn.execute(sql)]

    def search_text(self, kw: str, limit: int = 15):
        """按关键词在库里搜（内存窗口外的冷数据用）。

        ≥3 字走 FTS5 trigram（避免全表 LIKE），2 字及以下退回 LIKE。
        """
        kw = str(kw or "").strip()
        if not kw:
            return []
        try:
            if self.fts_ok and len(kw) >= 3:
                ids = self.fts_query(kw, int(limit) * 3)
                if ids:
                    marks = ",".join("?" * len(ids))
                    rows = self.conn.execute(
                        f"SELECT * FROM facts WHERE id IN ({marks}) "
                        "AND archived=0 AND stale=0 "
                        "ORDER BY w DESC LIMIT ?",
                        (*ids, int(limit))).fetchall()
                    if rows:
                        return [dict(r) for r in rows]
            rows = self.conn.execute(
                "SELECT * FROM facts WHERE archived=0 AND stale=0 "
                "AND text LIKE ? ESCAPE '\\' ORDER BY w DESC LIMIT ?",
                (self._like(kw), int(limit))).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def search_text_any(self, terms, limit: int = 200):
        """任一关键词命中（bigram/整词）的冷数据候选，供内存窗口下的去重/更正。"""
        ts = []
        for t in terms or []:
            t = str(t or "")
            if t.startswith("w:"):
                t = t[2:]
            if len(t) >= 2 and t not in ts:
                ts.append(t)
            if len(ts) >= 6:
                break
        if not ts:
            return []
        where = " OR ".join("text LIKE ? ESCAPE '\\'" for _ in ts)
        try:
            rows = self.conn.execute(
                f"SELECT * FROM facts WHERE archived=0 AND stale=0 "
                f"AND ({where}) ORDER BY w DESC LIMIT ?",
                (*[self._like(t) for t in ts], int(limit))).fetchall()
            return [dict(r) for r in rows]
        except Exception:
            return []

    def fact(self, fid: int):
        """按 id 取单条事实（内存窗口外的冷数据用）。"""
        try:
            row = self.conn.execute(
                "SELECT * FROM facts WHERE id=?", (int(fid),)).fetchone()
            return dict(row) if row else None
        except Exception:
            return None

    def archived_facts(self, limit: int = 30):
        rows = self.conn.execute(
            "SELECT id, text, short, uid, scope, ts FROM facts "
            "WHERE archived=1 ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def unarchive_facts(self, kw: str = "", fid: int = 0) -> int:
        """把归档事实恢复（归档项不在内存，直接改库）。"""
        if fid:
            cur = self.conn.execute(
                "UPDATE facts SET archived=0 WHERE id=? AND archived=1", (int(fid),))
        elif kw:
            cur = self.conn.execute(
                "UPDATE facts SET archived=0 WHERE archived=1 "
                "AND text LIKE ? ESCAPE '\\'", (self._like(kw),))
        else:
            return 0
        self.conn.commit()
        # 恢复的事实要重新进 FTS，索引在插件层重建
        return int(cur.rowcount or 0)

    def count_facts(self, active: bool = True) -> int:
        """全库事实计数（active=True 时排除归档/失效；不受内存窗口影响）。"""
        try:
            sql = "SELECT count(*) AS c FROM facts"
            if active:
                sql += " WHERE archived=0 AND stale=0"
            row = self.conn.execute(sql).fetchone()
            return int(row["c"]) if row else 0
        except Exception:
            return 0

    def count_low_conf(self, thr: float = 0.45) -> int:
        try:
            row = self.conn.execute(
                "SELECT count(*) AS c FROM facts WHERE archived=0 AND stale=0 "
                "AND conf IS NOT NULL AND conf < ?", (float(thr),)).fetchone()
            return int(row["c"]) if row else 0
        except Exception:
            return 0

    def count_archived(self) -> int:
        try:
            row = self.conn.execute(
                "SELECT count(*) AS c FROM facts WHERE archived=1").fetchone()
            return int(row["c"]) if row else 0
        except Exception:
            return 0

    def add_fact(self, text: str, kind: str = "fact", scope: str = "",
                 source: str = "", uid: str = "", valid_until: float = 0,
                 umo: str = "", sensitive: int = 0, event_day: str = "",
                 conf: float = 1.0, speaker: str = "", quote: str = "",
                 turn_id: str = "", verified: int = 0, commit: bool = True):
        text = (text or "").strip()
        if not text:
            return None
        base = _norm_text(text) + "|" + (scope or "")
        if uid:
            base += "|" + uid
        if umo:
            base += "|" + umo
        key = hashlib.sha1(base.encode()).hexdigest()
        short = _short_text(text)
        pinned = 1 if (kind or "") == "explicit" else 0
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO facts(text,kind,scope,source,ts,w,hits,pinned,stale,key,uid,short,valid_until,umo,sensitive,event_day,conf,speaker,quote,turn_id,verified) "
            "VALUES(?,?,?,?,?,1.0,0,?,0,?,?,?,?,?,?,?,?,?,?,?,?)",
            (text, kind or "fact", scope or "", source or "", time.time(), pinned, key,
             uid or "", short, float(valid_until or 0), umo or "",
             int(sensitive or 0), event_day or "",
             min(1.0, max(0.0, float(conf if conf is not None else 1.0))),
             speaker or "", quote or "", turn_id or "", int(verified or 0)),
        )
        if commit:
            self.conn.commit()
        if cur.rowcount <= 0:
            return None
        fid = cur.lastrowid
        self._fts_upsert(fid, text, short)
        try:
            n = self.conn.execute("DELETE FROM fact_vec WHERE fact_id=?", (fid,)).rowcount
            self.conn.commit()
            if n:
                self.vec_gen += 1
        except Exception as e:
            _err.hit("store.add_fact", e, warn=True)
            pass
        return fid

    def update_fact(self, fid: int, **kw):
        allowed = {"text", "kind", "scope", "w", "hits", "pinned", "stale",
                   "last_hit", "uid", "valid_until", "conf", "archived"}
        sets = [f"{k}=?" for k in kw if k in allowed]
        vals = [kw[k] for k in kw if k in allowed]
        if not sets:
            return
        self.conn.execute(f"UPDATE facts SET {','.join(sets)} WHERE id=?", (*vals, fid))
        self.conn.commit()
        if "text" in kw:
            row = self.conn.execute("SELECT short FROM facts WHERE id=?", (fid,)).fetchone()
            self._fts_upsert(fid, kw["text"], row["short"] if row else "")

    def bump_facts(self, items):
        """批量更新权重/命中（一次提交，减少每轮多次 fsync）。

        items: [(fact_id, w, hits, last_hit), ...]
        """
        if not items:
            return
        try:
            self.conn.executemany(
                "UPDATE facts SET w=?, hits=?, last_hit=? WHERE id=?",
                [(float(w), int(h), float(lh), int(fid))
                 for fid, w, h, lh in items])
            self.conn.commit()
        except Exception as e:
            _err.hit("bump_facts", e, warn=True)

    def replace_fact(self, fid: int, text: str, short: str, key: str,
                     valid_until: float = 0, event_day: str = ""):
        self.conn.execute(
            "UPDATE facts SET text=?, short=?, key=?, valid_until=?, event_day=? WHERE id=?",
            (text, short, key, float(valid_until or 0), event_day or "", fid))
        self.conn.execute("DELETE FROM fact_vec WHERE fact_id=?", (fid,))
        self._fts_upsert(fid, text, short)
        self.conn.commit()
        self.vec_gen += 1

    def delete_fact(self, fid: int):
        self.conn.execute("DELETE FROM facts WHERE id=?", (fid,))
        self.conn.execute("DELETE FROM fact_tags WHERE fact_id=?", (fid,))
        self.conn.execute("DELETE FROM fact_vec WHERE fact_id=?", (fid,))
        # 共现边也要清：否则 id 被复用后旧边会挂到新事实身上
        self.conn.execute("DELETE FROM fact_links WHERE a=? OR b=?",
                          (fid, fid))
        self._fts_delete(fid)
        self.conn.commit()
        self.vec_gen += 1

    def clean_tags(self, conn=None):
        """清掉指向已删事实的孤儿标签行。"""
        conn = conn if conn is not None else self.conn
        conn.execute(
            "DELETE FROM fact_tags WHERE fact_id NOT IN (SELECT id FROM facts)")
        conn.commit()

    def delete_by_keyword(self, kw: str) -> int:
        ids = [r["id"] for r in self.conn.execute(
            "SELECT id FROM facts WHERE text LIKE ? ESCAPE '\\'",
            (self._like(kw),)).fetchall()]
        cur = self.conn.execute(
            "DELETE FROM facts WHERE text LIKE ? ESCAPE '\\'", (self._like(kw),))
        self.conn.commit()
        for fid in ids:
            self._fts_delete(fid)
            # 关系边随事实一起清，避免孤儿边/复用 id 的假关联
            self.conn.execute("DELETE FROM fact_links WHERE a=? OR b=?",
                              (int(fid), int(fid)))
        self.conn.commit()
        self.clean_vecs()
        self.clean_tags()
        return cur.rowcount

    def trim(self, limit: int, retention_days: int):
        # 独立连接：trim 可能在 asyncio.to_thread 里跑，不能复用主连接
        c = sqlite3.connect(self.path, timeout=10.0)
        try:
            try:
                c.execute("PRAGMA busy_timeout=5000")
            except Exception:
                pass
            deleted = 0
            if retention_days > 0:
                cutoff = time.time() - retention_days * 86400
                # archived=0：归档是「移出热召回但不是删除」，trim 不能动它
                cur = c.execute(
                    "DELETE FROM facts WHERE pinned=0 AND kind != 'explicit' "
                    "AND archived=0 AND stale=1 AND ts < ?", (cutoff,))
                deleted += int(cur.rowcount or 0)
                cur = c.execute(
                    "DELETE FROM facts WHERE pinned=0 AND kind != 'explicit' "
                    "AND archived=0 AND ts < ? AND hits=0", (cutoff,))
                deleted += int(cur.rowcount or 0)
            if limit > 0:
                cur = c.execute(
                    "DELETE FROM facts WHERE pinned=0 AND kind != 'explicit' "
                    "AND archived=0 AND id NOT IN ("
                    " SELECT id FROM facts WHERE pinned=0 AND kind != 'explicit' "
                    " AND archived=0 ORDER BY w DESC, hits DESC, ts DESC LIMIT ?)",
                    (limit,))
                deleted += int(cur.rowcount or 0)
            # 引用已删除事实的孤儿边
            try:
                c.execute("DELETE FROM fact_links WHERE a NOT IN (SELECT id FROM facts) "
                          "OR b NOT IN (SELECT id FROM facts)")
            except Exception:
                pass
            c.commit()
            self.clean_vecs(c)
            self.clean_tags(c)
            if deleted:
                self._fts_rebuild(c)
        finally:
            c.close()

    # ---- episodes ----
    def put_episode(self, day: str, scope: str, summary: str, data: str):
        self.conn.execute(
            "INSERT INTO episodes(day,scope,summary,data,ts) VALUES(?,?,?,?,?) "
            "ON CONFLICT(day,scope) DO UPDATE SET summary=excluded.summary, "
            "data=excluded.data, ts=excluded.ts",
            (day, scope or "", summary or "", data or "", time.time()),
        )
        self.conn.commit()

    def get_episode(self, day: str, scope: str = ""):
        row = self.conn.execute(
            "SELECT * FROM episodes WHERE day=? AND scope=?", (day, scope or "")).fetchone()
        return dict(row) if row else None

    # ---- persona ----
    def add_persona(self, patch: str, fields: dict, reason: str = "", keep: int = 100):
        self.conn.execute(
            "INSERT INTO persona(patch,fields,reason,ts) VALUES(?,?,?,?)",
            (patch or "", json.dumps(fields or {}, ensure_ascii=False), reason or "", time.time()))
        keep = max(5, int(keep or 100))
        self.conn.execute(
            "DELETE FROM persona WHERE id NOT IN "
            "(SELECT id FROM persona ORDER BY id DESC LIMIT ?)", (keep,))
        self.conn.commit()

    def persona_versions(self, limit: int = 5):
        rows = self.conn.execute(
            "SELECT * FROM persona ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    # ---- meta / maintenance ----
    def get_meta(self, key: str):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value):
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)))
        self.conn.commit()

    def vacuum(self):
        """独立连接做 VACUUM，避免在工作线程里和主连接抢同一句柄。"""
        try:
            conn = sqlite3.connect(self.path, timeout=10.0)
            try:
                conn.execute("PRAGMA busy_timeout=5000")
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                conn.execute("VACUUM")
                conn.commit()
            finally:
                conn.close()
        except Exception:
            pass

    def backup_to(self, path: str):
        dest = sqlite3.connect(path)
        src = sqlite3.connect(self.path)
        try:
            src.backup(dest)
        finally:
            dest.close()
            src.close()

    def set_vec(self, fact_id: int, vec):
        try:
            self.conn.execute(
                "INSERT INTO fact_vec(fact_id,dim,vec) VALUES(?,?,?) "
                "ON CONFLICT(fact_id) DO UPDATE SET dim=excluded.dim, vec=excluded.vec",
                (int(fact_id), len(vec), json.dumps(vec)))
            self.conn.commit()
            self.vec_gen += 1
        except Exception as e:
            _err.hit("store.set_vec", e, warn=True)
            pass

    def get_vec(self, fact_id: int):
        try:
            row = self.conn.execute(
                "SELECT vec FROM fact_vec WHERE fact_id=?", (int(fact_id),)).fetchone()
            return json.loads(row["vec"]) if row and row["vec"] else None
        except Exception:
            return None

    def all_vecs(self):
        out = {}
        try:
            for r in self.conn.execute("SELECT fact_id, vec FROM fact_vec"):
                if r["vec"]:
                    out[int(r["fact_id"])] = json.loads(r["vec"])
        except Exception as e:
            _err.hit("store.all_vecs", e, warn=True)
            pass
        return out

    def missing_vecs(self, limit: int = 200):
        rows = self.conn.execute(
            "SELECT f.id, f.text FROM facts f LEFT JOIN fact_vec v ON v.fact_id=f.id "
            "WHERE v.fact_id IS NULL LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def episodes_since(self, day: str, limit: int = 14):
        rows = self.conn.execute(
            "SELECT * FROM episodes WHERE day >= ? ORDER BY day", (day,)).fetchall()
        return [dict(r) for r in rows][-limit:]

    def search_episodes(self, kw: str, limit: int = 30):
        rows = self.conn.execute(
            "SELECT * FROM episodes WHERE summary LIKE ? ESCAPE '\\' "
            "OR data LIKE ? ESCAPE '\\' ORDER BY day DESC LIMIT ?",
            (self._like(kw), self._like(kw), int(limit))).fetchall()
        return [dict(r) for r in rows]

    def clear_vecs(self, conn=None):
        conn = conn if conn is not None else self.conn
        try:
            conn.execute("DELETE FROM fact_vec")
            conn.commit()
            self.vec_gen += 1
        except Exception as e:
            _err.hit("store.clear_vecs", e, warn=True)
            pass

    def clean_vecs(self, conn=None):
        conn = conn if conn is not None else self.conn
        try:
            conn.execute(
                "DELETE FROM fact_vec WHERE fact_id NOT IN (SELECT id FROM facts)")
            conn.commit()
            self.vec_gen += 1
        except Exception as e:
            _err.hit("store.clean_vecs", e, warn=True)
            pass

    def add_review(self, kind: str, ids, text: str = "", reason: str = ""):
        ids_json = json.dumps(list(ids or []))
        dup = self.conn.execute(
            "SELECT id FROM memory_review WHERE status='pending' AND kind=? "
            "AND ids=? AND text=?", (kind, ids_json, text or "")).fetchone()
        if dup:
            return None
        cur = self.conn.execute(
            "INSERT INTO memory_review(kind,ids,text,reason,status,created_at) "
            "VALUES(?,?,?,?,'pending',?)",
            (kind, ids_json, text or "", reason or "", time.time()))
        self.conn.execute(
            "DELETE FROM memory_review WHERE id NOT IN "
            "(SELECT id FROM memory_review ORDER BY id DESC LIMIT 200)")
        self.conn.commit()
        return cur.lastrowid

    def pending_reviews(self, limit: int = 20):
        rows = self.conn.execute(
            "SELECT * FROM memory_review WHERE status='pending' "
            "ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def get_review(self, rid: int):
        row = self.conn.execute(
            "SELECT * FROM memory_review WHERE id=?", (int(rid),)).fetchone()
        return dict(row) if row else None

    def set_review(self, rid: int, status: str):
        self.conn.execute(
            "UPDATE memory_review SET status=?, decided_at=? WHERE id=?",
            (status, time.time(), int(rid)))
        self.conn.commit()

    def upsert_profile(self, uid: str, name: str = ""):
        if not uid:
            return
        now = time.time()
        row = self.conn.execute("SELECT * FROM profiles WHERE uid=?", (uid,)).fetchone()
        if row:
            nm = str(row["name"] or "")
            aliases = [x for x in str(row["aliases"] or "").split(",") if x]
            nm = nm or (name or "")[:40]
            a = (name or "").strip()[:40]
            if a and a != nm and a not in aliases:
                aliases.append(a)
            self.conn.execute(
                "UPDATE profiles SET name=?, aliases=?, updated=? WHERE uid=?",
                (nm, ",".join(aliases[-8:]), now, uid))
        else:
            self.conn.execute(
                "INSERT INTO profiles(uid,name,aliases,relation,note,updated) "
                "VALUES(?,?,?,'','',?)",
                (uid, (name or "")[:40], "", now))
        self.conn.commit()

    def profile(self, uid: str):
        row = self.conn.execute("SELECT * FROM profiles WHERE uid=?", (uid,)).fetchone()
        return dict(row) if row else None

    def profiles(self):
        return [dict(r) for r in
                self.conn.execute("SELECT * FROM profiles ORDER BY updated DESC").fetchall()]

    def set_profile_note(self, uid: str, note: str):
        if not uid:
            return
        self.upsert_profile(uid, "")
        self.conn.execute("UPDATE profiles SET note=?, updated=? WHERE uid=?",
                          ((note or "")[:300], time.time(), uid))
        self.conn.commit()

    def set_profile_field(self, uid: str, relation=None, closeness=None):
        """更新画像结构化字段（关系/亲密度），无字段变化则不动。"""
        if not uid:
            return
        self.upsert_profile(uid, "")
        sets, vals = [], []
        if relation is not None:
            sets.append("relation=?")
            vals.append(str(relation)[:20])
        if closeness is not None:
            sets.append("closeness=?")
            vals.append(min(5.0, max(0.0, float(closeness))))
        if sets:
            self.conn.execute(
                f"UPDATE profiles SET {','.join(sets)}, updated=? WHERE uid=?",
                (*vals, time.time(), uid))
            self.conn.commit()

    def add_history(self, fact: dict, reason: str = ""):
        try:
            self.conn.execute(
                "INSERT INTO fact_history(text,kind,scope,uid,reason,ts) "
                "VALUES(?,?,?,?,?,?)",
                (str(fact.get("text") or ""), str(fact.get("kind") or ""),
                 str(fact.get("scope") or ""), str(fact.get("uid") or ""),
                 reason or "", time.time()))
            self.conn.commit()
        except Exception as e:
            _err.hit("store.add_history", e, warn=True)
            pass

    def recent_history(self, limit: int = 10):
        rows = self.conn.execute(
            "SELECT * FROM fact_history ORDER BY id DESC LIMIT ?",
            (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    # ---- 事实快照（每日维护时存，/memory_rollback 回滚用）----
    def save_snapshot_safe(self, day: str, facts: list):
        """后台线程用：独立连接写快照，避免与事件循环主连接交错。"""
        data = json.dumps([dict(f) for f in (facts or [])], ensure_ascii=False)
        conn = sqlite3.connect(self.path, timeout=10.0)
        try:
            try:
                conn.execute("PRAGMA busy_timeout=5000")
            except Exception:
                pass
            conn.execute(
                "INSERT INTO fact_snapshots(day,data,ts,n) VALUES(?,?,?,?) "
                "ON CONFLICT(day) DO UPDATE SET data=excluded.data, ts=excluded.ts, "
                "n=excluded.n",
                (str(day or ""), data, time.time(), len(facts or [])))
            conn.commit()
        finally:
            conn.close()

    def save_snapshot(self, day: str, facts: list):
        data = json.dumps([dict(f) for f in (facts or [])], ensure_ascii=False)
        self.conn.execute(
            "INSERT INTO fact_snapshots(day,data,ts,n) VALUES(?,?,?,?) "
            "ON CONFLICT(day) DO UPDATE SET data=excluded.data, ts=excluded.ts, "
            "n=excluded.n",
            (str(day or ""), data, time.time(), len(facts or [])))
        self.conn.commit()

    def list_snapshots(self, limit: int = 20):
        rows = self.conn.execute(
            "SELECT day, ts, n FROM fact_snapshots "
            "ORDER BY ts DESC LIMIT ?", (int(limit),)).fetchall()
        return [{"day": r["day"], "ts": r["ts"], "n": int(r["n"] or 0)}
                for r in rows]

    def get_snapshot(self, day: str):
        row = self.conn.execute(
            "SELECT data FROM fact_snapshots WHERE day=?",
            (str(day or ""),)).fetchone()
        if not row or not row["data"]:
            return None
        try:
            data = json.loads(row["data"])
            return data if isinstance(data, list) else None
        except Exception:
            return None

    def trim_snapshots(self, keep: int):
        if keep <= 0:
            return
        self.conn.execute(
            "DELETE FROM fact_snapshots WHERE id NOT IN "
            "(SELECT id FROM fact_snapshots ORDER BY ts DESC LIMIT ?)",
            (int(keep),))
        self.conn.commit()

    def replace_facts(self, rows: list) -> int:
        """整库替换事实（回滚用）：保留原 id / 归档事实，重建 FTS，向量作废。

        快照里的内存记录可能没有 key（_add_fact 早期不填），这里按与
        add_fact 相同的规则重算，避免空串撞 facts.key 的 UNIQUE 约束；
        任何一行失败都整体回滚，绝不做「删完只写进一半」。
        """
        keep_archived = [dict(r) for r in
                         self.conn.execute(
                             "SELECT * FROM facts WHERE archived=1").fetchall()]
        cols = ("id,text,kind,scope,source,ts,w,hits,pinned,stale,last_hit,"
                "uid,short,umo,valid_until,key,sensitive,event_day,conf,"
                "speaker,quote,turn_id,verified,archived")
        marks = ",".join("?" * 24)

        def _vals(r, key=""):
            fid = int(r.get("id") or 0)
            return (fid if fid > 0 else None, str(r.get("text") or ""),
                    str(r.get("kind") or "fact"), str(r.get("scope") or ""),
                    str(r.get("source") or ""), float(r.get("ts") or time.time()),
                    float(r.get("w") or 1.0), int(r.get("hits") or 0),
                    int(r.get("pinned") or 0), int(r.get("stale") or 0),
                    float(r.get("last_hit") or 0), str(r.get("uid") or ""),
                    str(r.get("short") or ""), str(r.get("umo") or ""),
                    float(r.get("valid_until") or 0),
                    key or str(r.get("key") or ""),
                    int(r.get("sensitive") or 0), str(r.get("event_day") or ""),
                    float(r.get("conf") if r.get("conf") is not None else 1.0),
                    str(r.get("speaker") or ""), str(r.get("quote") or ""),
                    str(r.get("turn_id") or ""), int(r.get("verified") or 0),
                    int(r.get("archived") or 0))

        try:
            self.conn.execute("DELETE FROM facts")
            self.conn.execute("DELETE FROM fact_tags")
            # 回滚会重建 fact id，旧共现边必须一起清，避免挂到复用 id 的新事实上
            self.conn.execute("DELETE FROM fact_links")
            n = 0
            for r in rows or []:
                text = str(r.get("text") or "")
                scope = str(r.get("scope") or "")
                uid = str(r.get("uid") or "")
                umo = str(r.get("umo") or "")
                key = str(r.get("key") or "")
                if not key:
                    base = _norm_text(text) + "|" + scope
                    if uid:
                        base += "|" + uid
                    if umo:
                        base += "|" + umo
                    key = hashlib.sha1(base.encode()).hexdigest()
                self.conn.execute(
                    f"INSERT INTO facts({cols}) VALUES({marks})", _vals(r, key))
                n += 1
            # 归档事实不在快照里：原样放回（id 与快照冲突时以快照为准）
            for r in keep_archived:
                try:
                    self.conn.execute(
                        f"INSERT OR IGNORE INTO facts({cols}) VALUES({marks})",
                        _vals(r))
                except Exception as e:
                    _err.hit("replace_facts_archived", e, warn=True)
            if n != len(rows or []):
                raise ValueError(f"回滚写入不完整（{n}/{len(rows or [])}）")
            self.conn.commit()
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            raise
        self.clear_vecs()
        self._fts_rebuild()
        return n

    def auto_archive(self, cutoff: float) -> int:
        """把长期无人问津的事实移出热召回（归档不删除）。

        只归档：未 pin、非显式、未归档，且“最后命中/入库”早于 cutoff。
        """
        cur = self.conn.execute(
            "UPDATE facts SET archived=1 WHERE archived=0 AND pinned=0 "
            "AND kind != 'explicit' AND COALESCE(NULLIF(last_hit,0), ts) < ?",
            (float(cutoff),))
        self.conn.commit()
        # 注意：归档不改文本，FTS 无需重建（召回层会跳过 archived）
        return int(cur.rowcount or 0)

    # ---- 共现图谱：一起被召回的事实对加边（零依赖关系召回）----
    def bump_link(self, a: int, b: int, incr: float = 1.0, commit: bool = True):
        if a == b:
            return
        a, b = (a, b) if a < b else (b, a)
        self.conn.execute(
            "INSERT INTO fact_links(a,b,w) VALUES(?,?,?) "
            "ON CONFLICT(a,b) DO UPDATE SET w=w+excluded.w",
            (int(a), int(b), float(incr)))
        if commit:
            self.conn.commit()

    def links_of(self, ids, limit: int = 10):
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        params = [int(i) for i in ids] * 2 + [int(limit)]
        rows = self.conn.execute(
            f"SELECT a, b, w FROM fact_links WHERE a IN ({marks}) OR b IN ({marks}) "
            "ORDER BY w DESC LIMIT ?", params).fetchall()
        out = []
        idset = {int(i) for i in ids}
        for r in rows:
            a, b = int(r["a"]), int(r["b"])
            other = b if a in idset else a
            out.append({"other": other, "w": float(r["w"])})
        return out

    def prune_links(self, max_edges: int = 5000):
        """共现边超过上限时删掉权重最低的，防无限增长。"""
        n = self.conn.execute("SELECT count(*) AS c FROM fact_links").fetchone()["c"]
        if int(n or 0) <= max_edges:
            return 0
        self.conn.execute(
            "DELETE FROM fact_links WHERE (a,b) NOT IN "
            "(SELECT a,b FROM fact_links ORDER BY w DESC LIMIT ?)",
            (int(max_edges),))
        self.conn.commit()
        return max(0, int(n) - max_edges)

    def links_between(self, ids, limit: int = 80):
        """取给定事实集合内部的所有共现边（供面板图谱渲染）。"""
        idset = {int(i) for i in ids if i is not None}
        if len(idset) < 2:
            return []
        marks = ",".join("?" * len(idset))
        rows = self.conn.execute(
            f"SELECT a, b, w FROM fact_links WHERE a IN ({marks}) AND b IN ({marks}) "
            "ORDER BY w DESC LIMIT ?", (*sorted(idset) * 2, int(limit))).fetchall()
        return [(int(r["a"]), int(r["b"]), float(r["w"])) for r in rows]

    def link_edges(self, limit: int = 100000):
        """全部共现边（图谱多跳遍历用），返回 [(a, b, w)]，按权重降序。"""
        rows = self.conn.execute(
            "SELECT a, b, w FROM fact_links ORDER BY w DESC LIMIT ?",
            (int(limit),)).fetchall()
        return [(int(r["a"]), int(r["b"]), float(r["w"])) for r in rows]

    # ---- 实体/关系标签（/memory_rel 多跳查询用）----
    def set_fact_tags(self, fid: int, tags):
        if not fid:
            return
        self.conn.execute("DELETE FROM fact_tags WHERE fact_id=?", (int(fid),))
        for t in set(str(x).strip() for x in (tags or []) if str(x).strip()):
            self.conn.execute(
                "INSERT OR IGNORE INTO fact_tags(fact_id,tag) VALUES(?,?)",
                (int(fid), t[:20]))
        self.conn.commit()

    def facts_by_tag(self, tag: str, limit: int = 10, exclude_ids=None):
        exc = {int(i) for i in (exclude_ids or []) if i is not None}
        rows = self.conn.execute(
            "SELECT f.id, f.text, f.short, f.w, f.hits, f.ts, f.last_hit, f.stale, "
            "f.archived, f.sensitive, f.conf FROM facts f "
            "JOIN fact_tags t ON t.fact_id=f.id "
            "WHERE t.tag=? ORDER BY f.w DESC, f.hits DESC LIMIT ?",
            (str(tag), int(limit) * 3)).fetchall()
        out = [dict(r) for r in rows
               if int(r["id"]) not in exc and not r["stale"] and not r["archived"]]
        return out[:int(limit)]

    def tags_of(self, fids, limit: int = 20):
        if not fids:
            return []
        marks = ",".join("?" * len(fids))
        rows = self.conn.execute(
            f"SELECT tag, count(*) AS c FROM fact_tags WHERE fact_id IN ({marks}) "
            "GROUP BY tag ORDER BY c DESC LIMIT ?",
            (*[int(i) for i in fids], int(limit))).fetchall()
        return [(r["tag"], int(r["c"])) for r in rows]

    def tag_counts(self, limit: int = 30):
        """全部标签按出现次数排序（面板实体云用）。"""
        rows = self.conn.execute(
            "SELECT tag, count(*) AS c FROM fact_tags GROUP BY tag "
            "ORDER BY c DESC, tag LIMIT ?", (int(limit),)).fetchall()
        return [(r["tag"], int(r["c"])) for r in rows]

    def restore_from_db(self, db_path: str):
        """从另一个 memory.db 文件恢复核心表（同 restore_from_backup，直接给库文件）。

        注意：这里**不复用 self.conn**，而是新开一条写连接。
        restore 通常在后台线程执行（asyncio.to_thread），而 self.conn 仍可能被
        事件循环上的读/写使用；共用一条 sqlite 连接跨线程会互相打断事务。
        """
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(self.path, timeout=10.0)
        try:
            src.row_factory = sqlite3.Row
            try:
                dst.execute("PRAGMA busy_timeout=5000")
            except Exception:
                pass
            n_facts = 0
            # 旧边/旧快照先清掉：恢复后 id 会被新 facts 复用，留着会变成假关联；
            # 备份里有对应表则随表恢复（老备份没有就保持空）
            for t in ("fact_links", "fact_snapshots"):
                try:
                    dst.execute(f"DELETE FROM {t}")
                except Exception:
                    pass
            for table in ("facts", "episodes", "persona", "profiles",
                          "fact_history", "memory_review", "fact_tags",
                          "fact_links", "fact_snapshots", "self_mem",
                          "self_history", "meta"):
                try:
                    cols = [r[1] for r in
                            src.execute(f"PRAGMA table_info({table})")]
                    rows = src.execute(f"SELECT * FROM {table}").fetchall()
                    if table == "meta":
                        # schema_version 由当前程序管理，不能被旧备份降级
                        rows = [r for r in rows
                                if str(r["key"] if "key" in r.keys() else "") != "schema_version"]
                except Exception as e:
                    _err.hit("restore_db", e, warn=True)
                    continue
                # 目标列与备份列取交集，缺列（旧备份没有 conf 等）走默认值
                dst_cols = [r[1] for r in
                            dst.execute(f"PRAGMA table_info({table})")]
                common = [c for c in cols if c in dst_cols]
                dst.execute(f"DELETE FROM {table}")
                if rows and common:
                    q = ",".join("?" * len(common))
                    ins = ",".join(common)
                    vals = [[r[c] for c in common] for r in rows]
                    dst.executemany(
                        f"INSERT INTO {table}({ins}) VALUES({q})", vals)
                if table == "facts":
                    n_facts = len(rows)
            dst.commit()
            # 向量/FTS 维护也走 dst：本函数在 asyncio.to_thread 里跑，
            # 不能再碰事件循环线程的 self.conn（否则会提交/打断它的批写）
            self.clear_vecs(dst)
            self._fts_rebuild(dst)
            return n_facts
        except Exception:
            # 中途失败必须整体回滚，不能留下“部分表已清空”的半恢复库
            try:
                dst.rollback()
            except Exception:
                pass
            raise
        finally:
            src.close()
            dst.close()

    def restore_from_backup(self, zip_path: str):
        """从备份 zip 恢复核心表（facts/episodes/persona/profiles/reviews/元数据）。

        只动数据库，不动日记 md 文件；向量清空待重算。返回恢复的事实条数。
        """
        with zipfile.ZipFile(zip_path) as z:
            if "memory.db" not in z.namelist():
                raise ValueError("备份里没有 memory.db")
            with tempfile.TemporaryDirectory() as td:
                z.extract("memory.db", td)
                return self.restore_from_db(os.path.join(td, "memory.db"))

    def count(self, table: str) -> int:
        if table not in ("facts", "episodes", "persona", "fact_vec"):
            return 0
        try:
            row = self.conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
            return int(row["c"]) if row else 0
        except Exception:
            return 0

    def size(self) -> int:
        try:
            return os.path.getsize(self.path)
        except Exception:
            return 0
