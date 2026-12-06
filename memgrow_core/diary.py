# -*- coding: utf-8 -*-
"""日记 / 对话日志 / 成篇 / 导出（CacheFirst 的一部分，由 main.py 混入）。"""

import json
import os
import shutil
import time
from datetime import datetime, timedelta
from .base import logger
from . import paths as P
from .base import (
    _err,
)

class DiaryMixin:
    def diary_cmd_allowed(self, event) -> bool:
        if not self._group_id(event):
            return True
        if not bool(self.cfg.get("diary_private_only", True)):
            return True
        ids = {x.strip() for x in
               str(self.cfg.get("diary_admin_ids") or "").split(",") if x.strip()}
        return self._sender(event) in ids

    def _diary_expected_scopes(self, day: str):
        """按 diary_sep_group 推断某天应生成的日记 scope 集合。"""
        try:
            if not bool(self.cfg.get("diary_sep_group", True)):
                return {""}
            scopes = set()
            for t in self._day_turns(day):
                scopes.add(f"群{t.get('gid')}" if t.get("gid") else "私聊")
            return scopes or {""}
        except Exception:
            return {""}

    def _turns_path(self, day: str) -> str:
        try:
            os.makedirs(self.turns_dir, exist_ok=True)
        except Exception as e:
            _err.hit("_turns_path", e, warn=True)
            pass
        return os.path.join(self.turns_dir, f"{day[:7]}.jsonl")

    def _append_turn(self, rec: dict):
        with open(self._turns_path(rec["day"]), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _day_turns(self, day: str):
        p = self._turns_path(day)
        out = []
        if not os.path.exists(p):
            return out
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except Exception as e:
                        _err.hit("_day_turns", e, warn=False)
                        continue
                    if r.get("day") == day:
                        out.append(r)
        except Exception as e:
            _err.hit("_day_turns", e, warn=False)
            pass
        return out

    def _turns_text(self, turns) -> str:
        lines = []
        for t in turns:
            try:
                ts = datetime.fromtimestamp(float(t.get("ts") or 0), self._tz())
                hh = ts.strftime("%H:%M")
            except Exception:
                hh = "--:--"
            src = f"群{t.get('gid')}" if t.get("gid") else "私聊"
            lines.append(f"[{hh}][{src}][{t.get('name') or '用户'}] {t.get('u') or ''}")
            if t.get("b"):
                lines.append(f"    bot: {t.get('b')}")
        return "\n".join(lines)

    def _legacy_day_log(self, day: str) -> str:
        p = os.path.join(P.log, f"{day}.log")
        if not os.path.exists(p):
            return ""
        try:
            with open(p, "r", encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return ""

    def diary_record(self, event, bot_text: str):
        try:
            user_text = self._msg_text(event)
            if not user_text and not bot_text:
                return
            gid = self._group_id(event)
            # 与事实库一致：对话原文入库前脱敏（手机号/证件号/卡号）
            self._append_turn({
                "ts": time.time(),
                "day": self._day(),
                "umo": getattr(event, "unified_msg_origin", "") or "",
                "gid": gid,
                "uid": self._sender(event),
                "name": self._sender_name(event) or "用户",
                "u": self._redact(user_text[:400]),
                "b": self._redact((bot_text or "")[:400]),
            })
        except Exception as e:
            _err.hit("diary_record", e, warn=True)

    def _chunk_text(self, text: str):
        """按段落切块，尽量在换行处断开。"""
        size = int(self.cfg.get("diary_chunk_chars", 12000) or 0)
        maxn = int(self.cfg.get("diary_max_chunks", 4) or 4)
        if size <= 0 or len(text) <= size:
            return [text]
        # 先把超长单行硬切，保证每段都不超过 size
        lines = []
        for line in text.split("\n"):
            while len(line) > size:
                lines.append(line[:size])
                line = line[size:]
            lines.append(line)
        chunks, cur = [], ""
        for line in lines:
            if len(cur) + len(line) + 1 > size and cur:
                chunks.append(cur)
                cur = line
                if len(chunks) >= maxn:
                    break
            else:
                cur += ("\n" if cur else "") + line
        if cur and len(chunks) < maxn:
            chunks.append(cur)
        # 超出 maxn 的部分丢弃，并在最后一段标注
        if len(chunks) >= maxn and sum(len(c) for c in chunks) < len(text):
            chunks[-1] += "\n…（后续记录过多，已跳过）"
        return chunks

    def _diary_timeout(self) -> float:
        try:
            return float(max(10, min(600, int(self.cfg.get("diary_timeout", 120) or 120))))
        except Exception:
            return 120.0

    async def _sum_chunk(self, prov, day: str, key: str, body: str, idx: int, total: int):
        scope = f"（来源：{key}）" if key else ""
        if total == 1:
            ask = ("请写成一篇简短日记，300 字以内，写关键事件、情绪和结论，"
                   "不要逐条复述，不要分点。")
        else:
            ask = (f"这是当天记录的第 {idx}/{total} 段。请用 200 字以内记录本段的关键事件，"
                   "只写事实和情绪，不要写开头问候或结尾总结，不要分点。")
        prompt = f"以下是 {day} 的对话记录{scope}。{ask}\n\n<对话记录>\n{body}\n</对话记录>"
        try:
            return await self._llm(
                "diary_chunk", self._prompt("diary_chunk", prompt),
                self._prompt("diary_sys", "你是日记撰写者，语言简洁、克制、有画面感。"),
                timeout=self._diary_timeout(), provider=prov)
        except Exception as e:
            logger.warning(f"[memgrow] 分段总结失败：{e!r}")
            return ""

    async def _merge_parts(self, prov, day: str, key: str, parts) -> str:
        scope = f"（来源：{key}）" if key else ""
        joined = "\n".join(f"- {p}" for p in parts)
        prompt = (f"以下是 {day} 分段记录{scope}。请合并成一篇日记，300 字以内，"
                  "按时间顺序，去掉重复，保留关键事件和情绪，不要分点。\n\n"
                  f"<分段记录>\n{joined}\n</分段记录>")
        try:
            return await self._llm(
                "diary_merge", self._prompt("diary_merge", prompt),
                self._prompt("diary_sys", "你是日记撰写者，语言简洁、克制、有画面感。"),
                timeout=self._diary_timeout(), provider=prov)
        except Exception as e:
            logger.warning(f"[memgrow] 合并日记失败：{e!r}")
            return "\n".join(parts)

    async def _episode_json(self, prov, day: str, key: str, body: str):
        scope = f"（来源：{key}）" if key else ""
        prompt = (f"以下是 {day} 的对话记录{scope}。\n\n<对话>\n{body}\n</对话>\n请整理。")
        try:
            raw = await self._llm("diary", self._prompt("diary", prompt),
                                  self._prompt("diary_episode", self._EPISODE_SYS),
                                  timeout=self._diary_timeout(), provider=prov)
            data = self._parse_json(raw)
            if isinstance(data, dict) and (data.get("summary") or data.get("events")):
                return data
            if raw:
                return {"summary": raw[:600], "events": [], "highlights": [], "threads": []}
        except Exception as e:
            logger.warning(f"[memgrow] 日记结构化失败：{e!r}")
        return {}

    def _apply_episode_insights(self, data, key: str):
        """日记节点 -> 事实（可选）+ 人格观察（style 的证据来源）。"""
        data = data or {}
        if bool(self.cfg.get("evo_from_episode", True)):
            self._facts_from_episode(data.get("facts") or [], key)
        intents = data.get("persona_intents") or []
        if intents and bool(self.cfg.get("persona_intent_enable", True)):
            self.p_merge_intents(intents)

    def _facts_from_episode(self, facts, key: str) -> int:
        default = "group" if str(key or "").startswith("群") else "private"
        items = []
        for it in facts:
            if not isinstance(it, dict):
                continue
            # 说话人必须明确是用户；bot 的话/角色不明的摘要不进事实库
            if str(it.get("speaker") or "").strip().lower() != "user":
                continue
            text = str(it.get("text") or "").strip()
            if not text:
                continue
            if not text.startswith("用户"):
                text = "用户" + text
            sc = str(it.get("scope") or "").strip().lower()
            if sc not in ("group", "private"):
                sc = default
            items.append({"text": text, "kind": it.get("kind"), "scope": sc,
                          "speaker": "user", "quote": str(it.get("quote") or ""),
                          "verified": 1 if str(it.get("quote") or "").strip() else 0})
        if not items:
            return 0
        added = self._merge_facts(items)
        if added:
            logger.info(f"[memgrow] 日记派生事实 {added} 条（{key or '全部'}）")
        return added

    def _save_episode(self, day: str, scope: str, summary: str, data: dict):
        if not self.store:
            return
        try:
            self.store.put_episode(day, scope, summary,
                                   json.dumps(data, ensure_ascii=False))
            self._db_stats_cache = (0.0, {})
        except Exception as e:
            logger.warning(f"[memgrow] 写入日记节点失败：{e!r}")

    def _mirror_diary_files(self, names):
        """按 diary_export_dir 把日记 md 复制到外部目录（如 /sdcard/Download/AstrBot/日记）。

        Android 上 proot 与 /sdcard 是两层世界，这里做单向镜像；失败只计数不抛。
        """
        target = str(self.cfg.get("diary_export_dir") or "").strip()
        if not target or not names:
            return
        try:
            os.makedirs(target, exist_ok=True)
        except Exception as e:
            _err.hit("diary_mirror_mkdir", e, warn=True)
            return
        for name in names:
            src = os.path.join(P.diary, name)
            if not os.path.exists(src):
                continue
            try:
                shutil.copy2(src, os.path.join(target, name))
            except Exception as e:
                _err.hit("diary_mirror_copy", e, warn=True)

    def _render_diary_md(self, day: str, scope: str, summary: str, data: dict):
        name = f"{day}-{scope.lstrip('群')}.md" if scope else f"{day}.md"
        lines = [f"# {day}{(' ' + scope) if scope else ''}", "", summary]
        events = data.get("events") or []
        if events:
            lines += ["", "## 事件"]
            for e in events[:8]:
                if isinstance(e, dict):
                    what = str(e.get("what") or "").strip()
                    when = str(e.get("when") or "").strip()
                    if what:
                        lines.append(f"- {(when + ' ') if when else ''}{what}")
                elif e:
                    lines.append(f"- {e}")
        for k, title in (("highlights", "重点"), ("threads", "待续")):
            items = data.get(k) or []
            if items:
                lines += ["", f"## {title}"]
                for it in items[:3]:
                    lines.append(f"- {it}")
        with open(os.path.join(P.diary, name), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        self._mirror_diary_files([name])

    def _handoff_last_for(self, umo: str) -> float:
        if not isinstance(getattr(self, "_handoff_last", None), dict):
            try:
                self._handoff_last = {"": float(getattr(self, "_handoff_last", 0) or 0)}
            except Exception:
                self._handoff_last = {}
        return float((self._handoff_last or {}).get(umo, 0) or 0)

    def _handoff_mark(self, umo: str):
        try:
            if not isinstance(getattr(self, "_handoff_last", None), dict):
                self._handoff_last = {}
            self._handoff_last[umo] = time.time()
            if len(self._handoff_last) > 200:
                keep = sorted(self._handoff_last.items(),
                              key=lambda kv: float(kv[1] or 0))[-200:]
                self._handoff_last = dict(keep)
        except Exception:
            self._handoff_last = {}

    async def _handoff_generate(self, umo: str = ""):
        """上下文快满时，给「重置后的自己」写一篇交接日记（记忆日记式续命）。

        只在 diary_handoff_enable 且 diary_enable 时被调度；取当天最近若干轮
        对话记录，摘要成 ≤400 字交接笔记，存进 episodes 的 handoff 节点；
        下次检测到上下文被重置时自动注入一次。
        """
        if self._handoff_busy:
            return
        if not bool(self.cfg.get("diary_handoff_enable", False)) or not self.store:
            return
        self._handoff_busy = True
        try:
            today = self._day()
            turns = [t for t in self._day_turns(today)
                     if not umo or str(t.get("umo") or "") == umo][-40:]
            if not turns:
                self._handoff_mark(umo)
                self._save_state()
                return
            body = self._turns_text(turns)[-4000:]
            prov = await self._task_provider("handoff", None)
            if prov is None:
                return
            self_blk = self.self_model_text(None)
            prompt = (
                "这是你（聊天机器人）在上下文被压缩/重置前看到的一小段最近对话。\n"
                "写一篇给「重置后的自己」的交接笔记：用户是谁、最近在聊什么、"
                "有哪些不能忘的事实或约定、接下来该注意什么；如果下面有你的自我记忆，"
                "也要写清你是谁、你怎么说话、你答应过什么。200-350 字，"
                "只写有依据的，不要编造。\n\n<对话>\n" + body + "\n</对话>"
                + (("\n\n<关于你自己>\n" + self_blk + "\n</关于你自己>") if self_blk else ""))
            text = await self._llm(
                "diary_handoff", self._prompt("handoff", prompt),
                self._prompt("handoff_sys", "你是记忆交接员，语言简洁克制。"),
                timeout=self._diary_timeout(), provider=prov)
            text = (text or "").strip()
            if not text:
                self._handoff_mark(umo)
                self._save_state()
                return
            scope = f"handoff:{umo}" if umo else "handoff"
            self.store.put_episode("handoff", scope, text,
                                   json.dumps({"gen_ts": time.time(),
                                               "persona": self.patch,
                                               "p_fields": self.p_fields,
                                               "self": self.self_export()},
                                              ensure_ascii=False))
            self._db_stats_cache = (0.0, {})
            self._handoff_mark(umo)
            self._save_state()
            self._log_event("交接日记已生成")
            self._notify(self._t("notify_handoff", "🧳 交接日记已生成，/reset 后我会自动读它"))
            logger.info(f"[memgrow] 交接日记已生成（{len(text)} 字），"
                        "检测到上下文重置后自动注入一次")
        except Exception as e:
            self._handoff_mark(umo)
            self._save_state()
            logger.warning(f"[memgrow] 交接日记生成失败：{e!r}")
        finally:
            self._handoff_busy = False

    async def diary_weekly(self, umo: str = None) -> str:
        """把最近 7 天日记节点合并成周记（可选，默认关）。"""
        try:
            if not self.store or not bool(self.cfg.get("diary_weekly_enable", False)):
                return ""
            end = self._now()
            start = self._day(end - timedelta(days=7))
            eps = [e for e in self.store.episodes_since(start, limit=14)
                   if e.get("scope") not in ("week", "handoff")
                   and e.get("day", "") < self._day(end)]
            if bool(self.cfg.get("diary_sep_group", True)):
                # 分组模式下周报只用私聊/混合节点，避免把群聊内容写进可读的周记
                eps = [e for e in eps if (e.get("scope") or "") in ("", "私聊")]
            if len(eps) < 2:
                return ""
            iso = end.isocalendar()
            wid = f"W{iso[0]}-{int(iso[1]):02d}"
            if self.store.get_episode(wid, "week"):
                return ""
            prov = await self._task_provider("weekly", umo)
            if prov is None:
                return ""
            body = "\n".join(f"[{e['day']}] {e.get('summary') or ''}" for e in eps)
            prompt = (f"以下是最近一周的日记节点。请合并成周记，只输出 JSON，格式："
                      '{"summary":"300-400 字","highlights":["..."],"threads":["..."]}。\n\n'
                      f"<日记>\n{body}\n</日记>")
            raw = await self._llm("weekly", self._prompt("weekly", prompt),
                                  self._prompt("weekly_sys", "你是周记整理者，语言简洁，按时间顺序。"),
                                  timeout=self._diary_timeout(), provider=prov)
            data = self._parse_json(raw) or {}
            summary = str(data.get("summary") or raw[:600]).strip()
            if not summary:
                return ""
            self.store.put_episode(wid, "week", summary,
                                   json.dumps(data, ensure_ascii=False))
            self._db_stats_cache = (0.0, {})
            lines = [f"# {wid} 周记", "", summary]
            for k, title in (("highlights", "重点"), ("threads", "待续")):
                items = data.get(k) or []
                if items:
                    lines += ["", f"## {title}"] + [f"- {i}" for i in items[:5]]
            with open(os.path.join(P.diary, f"{wid}.md"), "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            self._mirror_diary_files([f"{wid}.md"])
            self._notify(self._t("notify_weekly", "🗓 周记已生成，发 /diary 查看"))
            logger.info(f"[memgrow] 周记已生成 {wid}")
            return summary
        except Exception as e:
            logger.warning(f"[memgrow] 周记生成失败：{e!r}")
            return ""

    async def diary_summarize(self, day: str, umo: str = None,
                              background: bool = False,
                              only_missing: bool = False) -> str:
        try:
            if background and self._chat_recent(120):
                logger.info("[memgrow] 聊天中，日记后台让路")
                return ""
            turns = self._day_turns(day)
            if turns:
                _moods = self.mood_day_summary(day)
                _mood_line = f"（今日情绪记录：{_moods}）\n" if _moods else ""
                if bool(self.cfg.get("diary_sep_group", True)):
                    groups = {}
                    for t in turns:
                        key = f"群{t.get('gid')}" if t.get("gid") else "私聊"
                        groups.setdefault(key, []).append(t)
                    # scope 只放「群号/私聊」，情绪行只拼进正文：
                    # 否则 scope/文件名/episodes 主键都会随情绪汇总变化
                    jobs = [(k, _mood_line + self._turns_text(v))
                            for k, v in groups.items()]
                else:
                    jobs = [("", _mood_line + self._turns_text(turns))]
            else:
                raw = self._legacy_day_log(day)
                if not raw:
                    return ""
                jobs = [("", raw)]

            prov = await self._task_provider("diary", umo)
            if prov is None:
                logger.warning("[memgrow] 日记生成：没有可用的对话模型（会话/默认均为空）")
                return ""

            bodies = []
            max_chars = int(self.cfg.get("diary_max_chars", 20000) or 20000)
            for key, body in jobs:
                if not body.strip():
                    continue
                if only_missing and self.store \
                        and self.store.get_episode(day, key):
                    continue   # 部分 scope 失败后的补跑：成功过的不要重生成
                if max_chars > 0 and len(body) > max_chars:
                    body = "…（更早的记录已省略）\n" + body[-max_chars:]
                chunks = self._chunk_text(body)
                if len(chunks) == 1:
                    data = await self._episode_json(prov, day, key, chunks[0])
                else:
                    logger.info(f"[memgrow] {day} 分段总结：{len(chunks)} 段")
                    parts = []
                    for i, ch in enumerate(chunks, 1):
                        if background and self._chat_recent(120):
                            logger.info("[memgrow] 聊天中，日记分段让路")
                            return ""
                        p = await self._sum_chunk(prov, day, key, ch, i, len(chunks))
                        if p:
                            parts.append(p)
                    if not parts:
                        data = {}
                    elif len(parts) == 1:
                        data = await self._episode_json(prov, day, key, parts[0])
                    else:
                        merged = await self._merge_parts(prov, day, key, parts)
                        data = await self._episode_json(prov, day, key, merged)
                summary = str((data or {}).get("summary") or "").strip()
                if not summary:
                    continue
                self._save_episode(day, key, summary, data)
                self._render_diary_md(day, key, summary, data)
                self._apply_episode_insights(data, key)
                try:
                    self.self_from_diary(day, key, summary)
                except Exception:
                    pass
                bodies.append(summary)
            logger.info(f"[memgrow] 日记已生成 {day}（{len(bodies)} 篇）")
            return "\n\n".join(bodies)
        except Exception as e:
            logger.warning(f"[memgrow] 日记生成失败：{e!r}")
            return ""
