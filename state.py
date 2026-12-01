# -*- coding: utf-8 -*-
"""状态、统计、缓存诊断与持久化（CacheFirst 的一部分，由 main.py 混入）。"""

import asyncio
import copy
import hashlib
import heapq
import json
import os
import time
from astrbot.api import logger
from . import paths as P
from .core import (
    _err,
    VERSION,
    PANEL_WRITE_ENABLED,
    _STAT_KEYS,
    _LLM_KEYS,
)


class StateMixin:
    def _schedule_status_write(self):
        """状态快照写入节流：3 秒内合并多次触发为一次。

        大库下每次记忆变更都全量体检+图谱+排序开销不小，连续变更（导入、批量删除、
        Agent 连续写）合并成一次快照。启动、/cf_status、/cf_set 仍即时写。
        """
        try:
            self._status_dirty = True
            if getattr(self, "_status_timer", None):
                return

            async def _flush():
                try:
                    await asyncio.sleep(3)
                    self._status_dirty = False
                    self._status_timer = None
                    data = self._build_status_data()
                    await asyncio.to_thread(
                        self._write_status_json, copy.deepcopy(data))
                except Exception:
                    self._status_timer = None

            self._status_timer = self._spawn(_flush())
        except Exception:
            self._write_status_file()

    def _notify(self, text: str):
        """低打扰通知：notify_enable 默认关、仅主人、仅低频事件调用（日记/周记/交接）。"""
        try:
            if not bool(self.cfg.get("notify_enable", False)):
                return
            umo = getattr(self, "_owner_umo", "") or ""
            if not umo:
                return
            ids = self._owner_ids()
            uid = getattr(self, "_owner_uid", "") or ""
            if ids and uid and uid not in ids:
                return
            self._log_event(f"通知主人：{text[:30]}")
            self._spawn(self._send_chain(umo, text))
        except Exception as e:
            _err.hit("_notify", e, warn=True)

    def _log_event(self, text: str):
        """事件时间线：最近 50 条，供 /cf_status 与面板排障。

        只记“发生了什么”，不记敏感内容（脱敏由调用方负责）。
        """
        try:
            now = self._now()
            self._events.append({"ts": time.time(),
                                 "hhmm": now.strftime("%m-%d %H:%M"),
                                 "text": str(text or "")[:60]})
            if len(self._events) > 50:
                self._events = self._events[-50:]
        except Exception:
            pass

    def _recall_engine_str(self) -> str:
        """当前召回引擎的展示名（面板 / cf_status / cf_recall_test 共用）。"""
        eng = str(self.cfg.get("memory_recall_engine") or "auto").lower()
        fts_on = bool(self.store and getattr(self.store, "fts_ok", False)
                      and eng != "legacy")
        return ("FTS5+bigram" if fts_on
                else ("bigram（legacy）" if eng == "legacy" else "bigram"))

    def _reviews_brief(self):
        """面板待审建议（最多 10 条，给前端渲染用）。"""
        try:
            rows = self.store.pending_reviews(10) if self.store else []
            out = []
            for r in rows:
                out.append({
                    "id": int(r.get("id") or 0),
                    "kind": str(r.get("kind") or ""),
                    "ids": str(r.get("ids") or ""),
                    "text": str(r.get("text") or "")[:80],
                    "reason": str(r.get("reason") or "")[:60],
                })
            return out
        except Exception as e:
            _err.hit("reviews_brief", e, warn=False)
            return []

    def _write_status_file(self):
        """同步写状态（启动/命令/测试用）；调度路径走后台线程。"""
        try:
            self._write_status_json(self._build_status_data())
        except Exception as e:
            logger.debug(f"[memgrow] 写状态面板失败（已忽略）：{e!r}")

    def _write_status_json(self, data):
        """只做 JSON 编码 + 原子写盘，不碰 self.facts/store，可在后台线程跑。"""
        try:
            root = os.path.join(P.BASE, "views", "panel")
            os.makedirs(root, exist_ok=True)
            tmp = os.path.join(root, f"status.json.{time.time_ns()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, os.path.join(root, "status.json"))
        except Exception as e:
            logger.debug(f"[memgrow] 构建状态面板失败（已忽略）：{e!r}")
            return {"updated": self._now().strftime("%Y-%m-%d %H:%M:%S"),
                    "health": [], "health_summary": {}}

    def _build_status_data(self):
        """只读状态快照：全部在事件循环里取数，返回可安全交给线程的数据。"""
        try:
            backups = []
            bdir = (str(self.cfg.get("backup_path") or "").strip()
                    or os.path.join(P.data, "backups"))
            if os.path.isdir(bdir):
                files = sorted(f for f in os.listdir(bdir)
                               if f.endswith((".zip", ".enc")))[-5:]
                for fn in files:
                    try:
                        backups.append({"name": fn,
                                        "kb": max(1, os.path.getsize(
                                            os.path.join(bdir, fn)) // 1024)})
                    except Exception as e:
                        _err.hit("_write_status_file", e, warn=True)
                        pass
            modules = {
                "diary": bool(self.cfg.get("diary_enable", True)),
                "evo": bool(self.cfg.get("evo_enable", True)),
                "persona": bool(self.cfg.get("persona_enable", True)),
                "chatin": bool(self.cfg.get("chatin_enable", False)),
                "memory": bool(self.cfg.get("memory_recall_enable", True)),
                "mood": bool(self.cfg.get("mood_enable", False)),
                "remind": bool(self.cfg.get("remind_enable", True)),
                "backup": bool(self.cfg.get("backup_enable", True)),
                "tools": bool(self.cfg.get("tools_enable", True)),
                "review": bool(self.cfg.get("memory_review_enable", False)),
            }
            try:
                health = self._check_basic()
            except Exception as e:
                health = [{"level": "bad", "text": f"体检执行失败：{e!r}", "fix": "看插件日志"}]
            summary = {"ok": 0, "warn": 0, "bad": 0}
            for h in health:
                summary[h["level"]] = summary.get(h["level"], 0) + 1
            st_db = self._db_stats()
            facts_view = []
            try:
                items = heapq.nlargest(
                    60,
                    (f for f in self.facts
                     if not f.get("stale") and not f.get("archived")),
                    key=lambda f: self._fact_w(f))
                for f in items:
                    facts_view.append({
                        "id": f.get("id"),
                        # 敏感事实在面板只显示标记，不显示内容
                        "text": "[私密]" if f.get("sensitive")
                                else str(f.get("short") or f.get("text") or "")[:40],
                        "uid": str(f.get("uid") or ""),
                        "scope": str(f.get("scope") or ""),
                        "sensitive": bool(f.get("sensitive")),
                        "low_conf": float(f.get("conf") if f.get("conf") is not None
                                          else 1.0) < 0.6,
                        "w": round(float(self._fact_w(f)), 2),
                    })
            except Exception as e:
                _err.hit("facts_view", e, warn=True)
            # 共现图谱数据（面板 canvas 力导图）：只用非敏感事实
            graph = {"nodes": [], "edges": []}
            try:
                gids = [f.get("id") for f in items if f.get("id") and not f.get("sensitive")]
                if len(gids) >= 2 and self.store:
                    edges = self.store.links_between(gids, 80)
                    graph["nodes"] = [{"id": f["id"],
                                       "label": f["text"][:12],
                                       "w": f["w"],
                                       "low_conf": f["low_conf"]} for f in facts_view
                                      if not f.get("sensitive")]
                    graph["edges"] = [{"a": a, "b": b, "w": round(w, 1)}
                                      for a, b, w in edges]
            except Exception as e:
                _err.hit("graph_view", e, warn=True)
            # 实体/标签云（面板点标签复制 /memory_rel 查询）
            tag_cloud = []
            try:
                if self.store:
                    tag_cloud = [{"tag": t, "n": n}
                                 for t, n in self.store.tag_counts(30)]
            except Exception as e:
                _err.hit("tag_cloud", e, warn=True)
            # 常用配置快照（面板快速开关区）
            common_cfg = {}
            for k in ("chatin_enable", "chatin_relevance_enable",
                      "memory_recall_always", "memory_embedding_enable",
                      "notify_enable", "webui_write_enable", "reply_delay_enable",
                      "antitemplate_enable", "memory_time_range_enable",
                      "diary_handoff_enable", "memory_auto_archive_enable",
                      "entity_llm_enable"):
                common_cfg[k] = bool(
                    self.cfg.get(k, False)) if k != "webui_write_enable" else False
            # 记忆状态四卡
            mem_stats = {"active": 0, "archived": 0, "low_conf": 0, "pending": 0}
            try:
                thr = self._cfg_f("memory_conf_threshold", 0.45)
                if self.store:
                    mem_stats = {
                        "active": self.store.count_facts(True),
                        "archived": self.store.count_archived(),
                        "low_conf": self.store.count_low_conf(thr),
                        "pending": st_db.get("pending", 0),
                    }
                else:
                    mem_stats = {
                        "active": sum(1 for f in self.facts
                                      if not f.get("stale") and not f.get("archived")),
                        "archived": 0,
                        "low_conf": 0,
                        "pending": st_db.get("pending", 0),
                    }
            except Exception as e:
                _err.hit("mem_stats", e, warn=True)
            # 最近情绪（面板展示）
            moods = []
            try:
                tl = self._mood_timeline or {}
                items = sorted(tl.items(), key=lambda kv: -(
                    float((kv[1][-1].get("ts", 0)) if kv[1] else 0) or 0))
                for _uid, lst in items[:8]:
                    moods.append({"uid": str(_uid),
                                  "recent": [str(x.get("e") or "") for x in lst[-3:]]})
            except Exception as e:
                _err.hit("moods", e, warn=True)
            # 近 7 天趋势
            trends = {"days": [], "chars": [], "adopt": [], "cache": []}
            try:
                for h in list(self._stat_hist or [])[-7:]:
                    trends["days"].append(str(h.get("day") or "")[-5:])
                    trends["chars"].append(int(h.get("chars") or 0))
                    sh = int(h.get("shown") or 0)
                    trends["adopt"].append(
                        round(int(h.get("adopted") or 0) / sh * 100) if sh else 0)
                for h in (self._cache_hist or [])[-7:]:
                    ci = int(h.get("chat_input") or 0)
                    trends["cache"].append(
                        round(int(h.get("chat_cached") or 0) / ci * 100) if ci else 0)
            except Exception as e:
                _err.hit("trends", e, warn=True)
            data = {
                "updated": self._now().strftime("%Y-%m-%d %H:%M:%S"),
                "health": health,
                "health_summary": summary,
                "version": VERSION,
                "engine": self._recall_engine_str(),
                "facts": (self.store.count_facts(True) if self.store
                          else len(self.facts)),
                "archived": (self.store.count_archived()
                             if self.store else 0),
                "episodes": st_db.get("episodes", 0),
                "reviews": st_db.get("pending", 0),
                "reviews_list": self._reviews_brief(),
                "db_kb": st_db.get("kb", 0),
                "inject": dict(self._stats or {}),
                "llm": self._llm_stats or {},
                "cache": self._cache_stats or {},
                "alloc": {"used": self._alloc_used or {}, "skip": self._alloc_skip or {},
                          "cut": self._alloc_cut or {}, "fail": self._inj_fail or {}},
                "cache_diag": self._cache_diagnosis(),
                "recall": self._recall_stats or {},
                "silent": dict(_err.n),
                "backups": backups,
                "modules": modules,
                "facts_view": facts_view,
                "events": self._events[-12:],
                "webui_write": bool(PANEL_WRITE_ENABLED
                                    and self.cfg.get("webui_write_enable", False)),
                "graph": graph,
                "tag_cloud": tag_cloud,
                "common_cfg": common_cfg,
                "moods": moods,
                "errors": _err.summary(10),
                "mem_stats": mem_stats,
                "trends": trends,
            }
            return data
        except Exception as e:
            logger.debug(f"[memgrow] 构建状态面板失败（已忽略）：{e!r}")
            return {"updated": self._now().strftime("%Y-%m-%d %H:%M:%S"),
                    "health": [], "health_summary": {}}

    @staticmethod
    def _age_text(ts, unit: str = "小时", digits: int = 1) -> str:
        try:
            ts = float(ts or 0)
        except Exception:
            ts = 0.0
        if ts <= 0:
            return "尚未更新"
        delta = time.time() - ts
        val = delta / 3600 if unit == "小时" else delta / 60
        return f"{val:.{digits}f} {unit}前"

    @staticmethod
    def _diff_snippet(old: str, new: str) -> str:
        old = old or ""
        new = new or ""
        i = 0
        while i < min(len(old), len(new)) and old[i] == new[i]:
            i += 1
        frag = new[max(0, i - 8): i + 36].replace("\n", " ").strip()
        return frag[:60]

    def _note_prefix(self, req, umo: str = ""):
        """记录本轮前缀（system / 工具表）是否变化，并统计前缀稳定率。"""
        try:
            self._cache_roll(self._day())
            now = getattr(req, "system_prompt", "") or ""
            h = hashlib.md5(now.encode()).hexdigest()
            sys_changed = bool(self._sys_hash and h != self._sys_hash)
            if sys_changed:
                self._sys_changes += 1
                self._sys_delta = self._diff_snippet(self._last_sys, now)
            self._sys_hash = h
            self._last_sys = now

            tools = getattr(getattr(req, "func_tool", None), "tools", []) or []
            names = sorted(str(getattr(t, "name", "")) for t in tools)
            th = hashlib.md5(",".join(names).encode()).hexdigest()
            tool_changed = bool(self._tool_hash and th != self._tool_hash)
            if tool_changed:
                self._tool_changes += 1
                old = set(self._tool_names or [])
                new = set(names)
                parts = []
                if new - old:
                    parts.append("新增 " + ",".join(sorted(new - old)[:4]))
                if old - new:
                    parts.append("移除 " + ",".join(sorted(old - new)[:4]))
                self._tool_delta = "；".join(parts)[:80]
            self._tool_hash = th
            self._tool_names = names

            n = len(getattr(req, "contexts", []) or [])
            prev = int((getattr(self, "_ctx_lens", {}) or {}).get(umo, 0) or 0)
            # 小会话 /reset 后 contexts 会从 3 变成 1，旧逻辑要求 prev>=8
            # 会漏掉，交接日记就不会注入；只要明显骤减就标记。
            if prev and n < prev * 0.6:
                self._ctx_rewrites += 1
                if not self._handoff_pending:
                    # 保留第一个触发会话，避免后一个会话把待注入目标覆盖掉
                    self._handoff_pending = True   # 上下文被重置：下一轮注入交接日记
                    self._handoff_umo = umo
            if not hasattr(self, "_ctx_lens"):
                self._ctx_lens = {}
            self._ctx_lens[umo] = n
            if len(self._ctx_lens) > 1000:
                self._ctx_lens = dict(list(self._ctx_lens.items())[-500:])
            self._ctx_len = n

            # 前缀稳定率：主对话每轮算一次，不依赖供应商是否上报 usage
            self._pfx_total = int(getattr(self, "_pfx_total", 0) or 0) + 1
            if not (sys_changed or tool_changed):
                self._pfx_ok = int(getattr(self, "_pfx_ok", 0) or 0) + 1
        except Exception as e:
            _err.hit("_note_prefix", e, warn=True)
            pass

    def _cache_roll(self, today: str):
        """跨天翻页：把前一天的数据压进 7 日历史，再清计数。"""
        if self._cache_day == today:
            return
        if self._cache_day and int(self._cache_stats.get("input") or 0) > 0:
            _c = (self._cache_by_purpose or {}).get("chat") or {}
            self._cache_hist.append({"day": self._cache_day,
                                     **self._cache_stats,
                                     "pfx_ok": self._pfx_ok,
                                     "pfx_total": self._pfx_total,
                                     "chat_input": int(_c.get("input") or 0),
                                     "chat_cached": int(_c.get("cached") or 0)})
            self._cache_hist = self._cache_hist[-7:]
        self._cache_day = today
        self._cache_stats = {"cached": 0, "input": 0, "calls": 0}
        self._cache_by_purpose = {}
        self._sys_changes = 0
        self._tool_changes = 0
        self._ctx_rewrites = 0
        self._pfx_ok = 0
        self._pfx_total = 0
        self._sys_delta = ""
        self._tool_delta = ""

    def _stat_cache(self, cached: int, total: int, purpose: str = ""):
        if int(total or 0) <= 0:
            return
        self._cache_roll(self._day())
        st = self._cache_stats
        st["cached"] += max(0, int(cached))
        st["input"] += max(0, int(total))
        st["calls"] += 1
        p = self._cache_by_purpose.setdefault(
            purpose or "other", {"cached": 0, "input": 0, "calls": 0})
        p["cached"] += max(0, int(cached))
        p["input"] += max(0, int(total))
        p["calls"] += 1

    def _cache_diagnosis(self) -> dict:
        """分两套口径：主对话（供应商上报）与插件自身调用（一次性小请求）。"""
        st = self._cache_stats or {}
        total = int(st.get("input") or 0)
        cached = int(st.get("cached") or 0)
        rate = (cached / total) if total else 0.0

        chat = (self._cache_by_purpose or {}).get("chat") or {}
        chat_in = int(chat.get("input") or 0)
        chat_cached = int(chat.get("cached") or 0)
        chat_rate = (chat_cached / chat_in) if chat_in else None
        chat_calls = int(chat.get("calls") or 0)

        side_in = max(0, total - chat_in)
        side_cached = max(0, cached - chat_cached)
        side_rate = (side_cached / side_in) if side_in else None

        pfx_total = int(getattr(self, "_pfx_total", 0) or 0)
        pfx_rate = (int(getattr(self, "_pfx_ok", 0) or 0) / pfx_total) if pfx_total else None

        prev = [h for h in (self._cache_hist or [])
                if int(h.get("chat_input") or 0) > 0]
        prev_in = sum(int(h.get("chat_input") or 0) for h in prev)
        prev_cached = sum(int(h.get("chat_cached") or 0) for h in prev)
        prev_rate = (prev_cached / prev_in) if prev_in else None
        base = chat_rate if chat_rate is not None else rate
        drop = ((prev_rate - base) * 100) if (prev_rate is not None and base) else 0.0

        reasons = []
        changes = []
        if self._sys_changes:
            changes.append(f"system {self._sys_changes} 次")
        if self._tool_changes:
            changes.append(f"工具表 {self._tool_changes} 次")
        if self._ctx_rewrites:
            changes.append(f"历史重写 {self._ctx_rewrites} 次")
        if changes:
            reasons.append("前缀变化：" + "、".join(changes))
            if self._sys_delta:
                reasons.append(f"system 片段：{self._sys_delta}")
            if self._tool_delta:
                reasons.append(f"工具表变化：{self._tool_delta}")
        if chat_rate is None and pfx_total:
            reasons.append("主对话 usage 未上报（流式或供应商不支持），看前缀稳定率")
        avg_in = (total / st.get("calls", 1)) if st.get("calls") else 0
        if prev_in and prev:
            prev_avg = prev_in / max(1, sum(int(h.get("calls") or 0) for h in prev))
            if prev_avg and avg_in > prev_avg * 1.4:
                reasons.append("单次上下文比之前长，可能触发压缩/重写")
        side = sorted(((k, v) for k, v in (self._cache_by_purpose or {}).items() if k != "chat"),
                      key=lambda kv: -int(kv[1].get("input") or 0))
        if side and side_in:
            name, p = side[0]
            share = int(p.get("input") or 0) / max(1, side_in) * 100
            label = {"mood": "判读", "diary": "日记", "persona": "人格",
                     "evo": "进化", "profile": "画像",
                     "memory_review": "记忆整理"}.get(name, name)
            if name in ("mood", "diary", "persona", "evo", "profile",
                        "memory_review") and share >= 40:
                reasons.append(f"插件侧主要是「{label}」这类一次性调用（占 {share:.0f}%），低命中正常")
        if st.get("calls") and avg_in and avg_in < 500:
            reasons.append("单次输入偏短（会话短/间隔久），缓存容易过期")
        if not reasons:
            if pfx_rate is not None and pfx_rate >= 0.99 and chat_rate is not None:
                reasons.append("前缀稳定、主对话有命中，未见异常")
            else:
                reasons.append("样本不足或正常波动")
        return {"rate": rate, "prev_rate": prev_rate, "drop_pp": drop,
                "chat_rate": chat_rate, "chat_input": chat_in, "chat_cached": chat_cached,
                "chat_calls": chat_calls, "side_rate": side_rate, "side_input": side_in,
                "pfx_rate": pfx_rate, "pfx_total": pfx_total,
                "reasons": reasons,
                "alert": bool(prev_rate is not None
                              and chat_in >= int(self.cfg.get("cache_alert_min_input", 1000) or 1000)
                              and drop >= float(self.cfg.get("cache_alert_drop_pp", 15) or 15))}

    def _stat_llm(self, purpose: str, cin: int, cout: int):
        today = self._day()
        if self._llm_day != today:
            self._llm_day = today
            self._llm_stats = {}
        st = self._llm_stats.setdefault(purpose, {"calls": 0, "in": 0, "out": 0})
        st["calls"] += 1
        st["in"] += int(cin)
        st["out"] += int(cout)

    @staticmethod
    def _st_dict(v):
        return dict(v) if isinstance(v, dict) else {}

    @staticmethod
    def _st_list(v):
        return list(v) if isinstance(v, (list, tuple)) else []

    @staticmethod
    def _st_float(v, default=0.0):
        try:
            return float(v)
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _st_int(v, default=0):
        try:
            return int(v)
        except (TypeError, ValueError):
            return int(default)

    @staticmethod
    def _st_str(v):
        return v if isinstance(v, str) else ""

    def _load_all(self):
        st = {}
        try:
            if os.path.exists(P.state):
                with open(P.state, "r", encoding="utf-8") as f:
                    st = json.load(f) or {}
                if not isinstance(st, dict):
                    raise ValueError("state.json 顶层不是 JSON 对象")
        except Exception as e:
            st = {}
            logger.warning(f"[memgrow] 读取状态失败：{e!r}")
            # 坏文件先改名保留，别让后面的 _save_state 用默认值把它覆盖掉
            try:
                os.replace(P.state, P.state + ".bad")
                logger.warning("[memgrow] 已把损坏的 state.json 改名为 state.json.bad")
            except Exception:
                pass
        self.p_intents = [x for x in self._st_list(st.get("p_intents"))
                          if isinstance(x, dict) and x.get("text")]
        self.reminder_day = self._st_str(st.get("reminder_day"))
        self.p_last = self._st_float(st.get("p_last"))
        self.chat_in = self._st_dict(st.get("chat_in"))
        self._mood_hist = self._st_dict(st.get("mood_hist"))
        self.reminders = [{k: v for k, v in r.items() if k != "firing"}
                          for r in self._st_list(st.get("reminders"))
                          if isinstance(r, dict) and not r.get("done")][-50:]
        self.backup_last = self._st_float(st.get("backup_last"))
        self.diary_done = self._st_str(st.get("diary_done"))
        self.backup_day = self._st_str(st.get("backup_day"))
        self.evo_rounds = self._st_int(st.get("evo_rounds"))
        self.p_rounds = self._st_int(st.get("p_rounds"))
        self._stat_day = self._st_str(st.get("stat_day"))
        _stats = self._st_dict(st.get("stats"))
        self._stats = {k: self._st_int(v) for k, v in _stats.items()
                       if k in _STAT_KEYS}
        self.style_day = self._st_str(st.get("style_day"))
        self.style_source = self._st_str(st.get("style_source"))
        self._llm_day = self._st_str(st.get("llm_day"))
        _llm = self._st_dict(st.get("llm_stats"))
        self._llm_stats = {k: v for k, v in _llm.items()
                           if k in _LLM_KEYS and isinstance(v, dict)}
        _cs = self._st_dict(st.get("cache_stats"))
        self._cache_stats = {k: self._st_int(_cs.get(k)) for k in
                             ("cached", "input", "calls")}
        self._cache_hist = [x for x in self._st_list(st.get("cache_hist"))
                            if isinstance(x, dict)]
        self._cache_by_purpose = self._st_dict(st.get("cache_by_purpose"))
        self._sys_changes = self._st_int(st.get("sys_changes"))
        self._tool_changes = self._st_int(st.get("tool_changes"))
        self._ctx_rewrites = self._st_int(st.get("ctx_rewrites"))
        self._sys_delta = self._st_str(st.get("sys_delta"))
        self._tool_delta = self._st_str(st.get("tool_delta"))
        self._cache_day = self._st_str(st.get("cache_day"))
        self._alloc_day = self._st_str(st.get("alloc_day"))
        self._pfx_ok = self._st_int(st.get("pfx_ok"))
        self._pfx_total = self._st_int(st.get("pfx_total"))
        self._alloc_used = {k: self._st_int(v) for k, v in
                            self._st_dict(st.get("alloc_used")).items()
                            if k in _STAT_KEYS}
        self._alloc_alloc = self._st_dict(st.get("alloc_alloc"))
        self._alloc_skip = {k: self._st_int(v) for k, v in
                            self._st_dict(st.get("alloc_skip")).items()
                            if k in _STAT_KEYS}
        self._alloc_cut = {k: self._st_int(v) for k, v in
                           self._st_dict(st.get("alloc_cut")).items()
                           if k in _STAT_KEYS}
        self._inj_fail = {k: self._st_int(v) for k, v in
                          self._st_dict(st.get("inj_fail")).items()
                          if k in _STAT_KEYS}
        _rs = self._st_dict(st.get("recall_stats"))
        self._recall_stats = {"shown": self._st_int(_rs.get("shown")),
                              "adopted": self._st_int(_rs.get("adopted"))}
        self.profile_month = self._st_str(st.get("profile_month"))
        self.profile_done = [x for x in self._st_list(st.get("profile_done"))
                             if isinstance(x, str)]
        self._last_user_ts = 0.0
        self.review_week = self._st_str(st.get("review_week"))
        _hl = st.get("handoff_last", 0)
        if isinstance(_hl, dict):
            self._handoff_last = {str(k): self._st_float(v)
                                  for k, v in _hl.items()}
        else:
            # 兼容旧版单个 float
            self._handoff_last = {"": self._st_float(_hl)}
        _jobs = self._st_dict(st.get("jobs"))
        self._jobs = {}
        for _k, _v in _jobs.items():
            try:
                self._jobs[str(_k)] = float(_v)
            except (TypeError, ValueError):
                continue
        self._events = [x for x in self._st_list(st.get("events"))
                        if isinstance(x, dict)]
        self._owner_umo = self._st_str(st.get("owner_umo"))
        self._owner_uid = self._st_str(st.get("owner_uid"))
        if (self._owner_umo and self._owner_uid
                and self._owner_ids() and self._owner_uid not in self._owner_ids()):
            # 换过主人：旧通知会话不再可信，等新主人私聊一次再恢复
            self._owner_umo = ""
            self._owner_uid = ""
        self._stat_hist = [x for x in self._st_list(st.get("stat_hist"))
                           if isinstance(x, dict)]
        _mt = self._st_dict(st.get("mood_timeline"))
        self._mood_timeline = {str(k): v for k, v in _mt.items()
                               if isinstance(v, list)}
        self.cfg_ver = self._read_cfg_ver()
        if self.cfg_ver < self.CFG_VER:
            self._apply_cfg_defaults()
            self._write_cfg_ver()
            self.cfg_ver = self.CFG_VER

        # ---- 人格：DB 版本优先，其次 state.json（v2 兼容）----
        try:
            rows = self.store.persona_versions(1) if self.store else []
            if rows:
                r = rows[0]
                try:
                    self.p_fields = json.loads(r.get("fields") or "{}") or {}
                except Exception:
                    self.p_fields = {}
                self.patch = (r.get("patch") or "").strip() or self._compose_patch()
            else:
                legacy = (st.get("patch") or "").strip()
                self.p_fields = {"custom": legacy} if legacy else {}
                self.patch = legacy
                if legacy and self.store:
                    self.store.add_persona(legacy, self.p_fields, "import v2")
            hist = [x for x in self._st_list(st.get("p_history"))
                    if isinstance(x, dict)]
            if self.store:
                _lim = self._persona_hist_limit()
                vers = self.store.persona_versions(
                    _lim if _lim > 0 else 100000)
                if len(vers) > 1:
                    hist = [{"text": v.get("patch", ""), "ts": v.get("ts", 0),
                             "note": v.get("reason", "")} for v in vers[1:]]
            self.p_history = hist
        except Exception as e:
            logger.warning(f"[memgrow] 载入人格失败：{e!r}")
            self.patch = st.get("patch", "") or ""
            self.p_fields = {"custom": self.patch} if self.patch else {}
            self.p_history = st.get("p_history", []) or []

        # ---- 初始人格（补丁为空时用 persona_seed）----
        try:
            seed = str(self.cfg.get("persona_seed") or "").strip()
            if not self.patch and seed:
                self.p_fields = {"custom": seed}
                self.patch = self._compose_patch()
                self.p_last = time.time()
                self._save_persona_version("seed")
                self._save_state()
        except Exception as e:
            logger.warning(f"[memgrow] 初始人格加载失败：{e!r}")

        # ---- 事实库：DB 优先，旧 facts.json 自动迁移 ----
        try:
            self.facts = self.store.facts(False) if self.store else []
            if not self.facts and os.path.exists(P.facts):
                with open(P.facts, "r", encoding="utf-8") as f:
                    data = json.load(f)
                for it in data.get("facts", []) or []:
                    if self.store:
                        self.store.add_fact(str(it.get("text") or ""),
                                            str(it.get("kind") or "fact"),
                                            str(it.get("scope") or ""), "import")
                    else:
                        # 退化为内存模式时也要能读回旧存档，否则重启就「清空」
                        self.facts.append({
                            "id": 0, "text": str(it.get("text") or ""),
                            "kind": str(it.get("kind") or "fact"),
                            "scope": str(it.get("scope") or ""),
                            "source": "import", "ts": float(it.get("ts") or time.time()),
                            "w": float(it.get("w") or 1.0),
                            "hits": int(it.get("hits") or 0),
                            "pinned": int(it.get("pinned") or 0),
                            "stale": 0, "last_hit": float(it.get("last_hit") or 0),
                            "uid": str(it.get("uid") or ""),
                            "short": str(it.get("short") or ""),
                            "valid_until": float(it.get("valid_until") or 0),
                            "umo": str(it.get("umo") or ""),
                            "sensitive": int(it.get("sensitive") or 0),
                            "event_day": str(it.get("event_day") or ""),
                            "conf": float(it.get("conf") if it.get("conf") is not None else 1.0),
                        })
                self.evo_last = float(data.get("last_run", 0) or 0)
                self.facts = self.store.facts(False) if self.store else self.facts
            elif not self.evo_last and self.store:
                try:
                    self.evo_last = float(self.store.get_meta("evo_last") or 0)
                except Exception:
                    self.evo_last = 0.0
        except Exception as e:
            logger.warning(f"[memgrow] 读取事实库失败：{e!r}")
            self.facts = []
        self.facts = self._mem_window(self.facts)
        self._rebuild_index()

    def _reload_all(self):
        """恢复/导入/自愈后重载内存态（事实 + 人格 + 提醒等）。

        `_load_all` 是给启动路径写的，这里包一层：出问题至少把事实重载回来，
        不能让面板/命令继续拿旧 id 操作新库。
        """
        try:
            self._load_all()
        except Exception as e:
            _err.hit("reload_all", e, warn=True)
            try:
                self._reload_facts()
            except Exception as e2:
                _err.hit("reload_all_facts", e2, warn=True)

    @staticmethod
    def _cfg_ver_path() -> str:
        return os.path.join(P.data, "cfg_ver")

    def _read_cfg_ver(self) -> int:
        try:
            with open(self._cfg_ver_path(), "r", encoding="utf-8") as f:
                return int(f.read().strip() or 0)
        except Exception:
            return 0

    def _write_cfg_ver(self):
        try:
            os.makedirs(P.data, exist_ok=True)
            path = self._cfg_ver_path()
            tmp = f"{path}.{time.time_ns()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(str(self.CFG_VER))
            os.replace(tmp, path)
        except Exception as e:
            logger.warning(f"[memgrow] 写配置版本失败：{e!r}")

    def _apply_cfg_defaults(self):
        """老配置升级：只补缺失的结构参数，不强行打开行为开关（1.0.1 起）。"""
        vals = {
            "mood_timeout": 6,
            "mood_confidence": 0.7, "mood_min_inject": 0.4,
            "mood_shadow": False, "persona_judge_shadow": False,
        }
        try:
            add = {k: v for k, v in vals.items() if k not in self.cfg}
            if not add:
                return
            saver = getattr(self.cfg, "save_config", None)
            if saver:
                saver(add)
            self.cfg.update(add)
            logger.info(f"[memgrow] 已补全缺失参数：{','.join(sorted(add))}")
        except Exception as e:
            logger.warning(f"[memgrow] 补全参数失败：{e!r}")

    def _save_state_soon(self):
        """高频状态（接话计数、轮次计数）合并 2 秒写一次；关键路径仍走 _save_state。"""
        try:
            if getattr(self, "_state_timer", None) is not None:
                self._state_dirty = True
                return
            self._state_dirty = True

            async def _flush():
                try:
                    await asyncio.sleep(2)
                    self._state_timer = None
                    if self._state_dirty:
                        self._state_dirty = False
                        self._save_state()
                except Exception:
                    self._state_timer = None

            t = self._spawn(_flush())
            if t is None:
                self._state_timer = None
                self._save_state()
            else:
                self._state_timer = t
        except Exception:
            self._save_state()

    def _save_state(self):
        # 立刻保存时取消尚未执行的延迟写，避免重复覆盖
        self._state_dirty = False
        try:
            t = getattr(self, "_state_timer", None)
            if t is not None and not t.done():
                t.cancel()
        except Exception:
            pass
        self._state_timer = None
        try:
            st = {
                "patch": self.patch,
                "p_intents": sorted(self.p_intents, key=lambda x: float(x.get("w") or 1.0),
                                    reverse=True)[
                    : (int(self.cfg.get("persona_intent_max", 8) or 0) or None)],
                "reminder_day": self.reminder_day,
                "p_history": (self.p_history[-self._persona_hist_limit():]
                              if self._persona_hist_limit() > 0 else self.p_history),
                "p_last": self.p_last,
                "chat_in": self.chat_in,
                "mood_hist": (self._mood_hist if bool(self.cfg.get("mood_hist_persist", False)) else {}),
                "reminders": [{k: v for k, v in r.items() if k != "firing"}
                              for r in self.reminders if not r.get("done")][-50:],
                "backup_last": self.backup_last,
                "diary_done": self.diary_done,
                "backup_day": self.backup_day,
                "evo_rounds": self.evo_rounds,
                "p_rounds": self.p_rounds,
                "stat_day": self._stat_day,
                "stats": self._stats,
                "style_day": self.style_day,
                "style_source": self.style_source,
                "llm_day": self._llm_day,
                "llm_stats": self._llm_stats,
                "cache_stats": self._cache_stats,
                "cache_hist": self._cache_hist[-7:],
                "cache_by_purpose": self._cache_by_purpose,
                "sys_changes": self._sys_changes,
                "tool_changes": self._tool_changes,
                "ctx_rewrites": self._ctx_rewrites,
                "sys_delta": self._sys_delta,
                "tool_delta": self._tool_delta,
                "recall_stats": self._recall_stats,
                "profile_month": self.profile_month,
                "profile_done": self.profile_done,
                "cache_day": self._cache_day,
                "alloc_day": self._alloc_day,
                "pfx_ok": self._pfx_ok,
                "pfx_total": self._pfx_total,
                "alloc_used": self._alloc_used,
                "alloc_alloc": self._alloc_alloc,
                "alloc_skip": self._alloc_skip,
                "alloc_cut": self._alloc_cut,
                "inj_fail": self._inj_fail,
                "review_week": self.review_week,
                "handoff_last": self._handoff_last,
                "jobs": self._jobs,
                "events": self._events[-50:],
                "owner_umo": self._owner_umo,
                "owner_uid": self._owner_uid,
                "stat_hist": (self._stat_hist or [])[-7:],
                "mood_timeline": self._mood_timeline or {},
            }
            tmp = P.state + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(st, f, ensure_ascii=False, indent=2)
            os.replace(tmp, P.state)
        except Exception as e:
            logger.warning(f"[memgrow] 保存状态失败：{e!r}")

    def _save_facts(self):
        self._facts_dirty = False
        try:
            if not self.store:
                # 无数据库时也落一份 facts.json：否则记忆只活在内存里，重启全丢
                tmp = P.facts + ".tmp"
                rows = [{k: v for k, v in f.items() if k != "_dirty"}
                        for f in (self.facts or [])]
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"facts": rows, "last_run": self.evo_last},
                              fh, ensure_ascii=False)
                os.replace(tmp, P.facts)
                return
            for f in self.facts:
                if f.pop("_dirty", False) and f.get("id"):
                    self.store.update_fact(f["id"], w=float(f.get("w") or 1.0),
                                           hits=int(f.get("hits") or 0))
            self.store.set_meta("evo_last", self.evo_last)
        except Exception as e:
            logger.warning(f"[memgrow] 保存事实失败：{e!r}")
