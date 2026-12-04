# -*- coding: utf-8 -*-
"""群聊接话 / 判读 / 话题 / 反模板（CacheFirst 的一部分，由 main.py 混入）。"""

import json
import re
import time
from astrbot.api import logger
from .core import (
    _err,
)

class ChatMixin:
    def _parse_json(self, text: str):
        text = (text or "").strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except Exception as e:
            _err.hit("_parse_json", e, warn=False)
            pass
        dec = json.JSONDecoder()
        for m in re.finditer(r"\{", text):
            try:
                obj, _ = dec.raw_decode(text[m.start():])
            except Exception as e:
                _err.hit("_parse_json", e, warn=False)
                continue
            if isinstance(obj, dict):
                return obj
        return None

    def _mood_key(self, event) -> str:
        try:
            return f"{self._group_id(event)}:{self._sender(event)}:{self._msg_text(event)[:80]}"
        except Exception:
            return ""

    def _command_names(self) -> set:
        """已注册指令名集合（含别名），用于跳过对命令消息的判读。"""
        if self._cmd_names is not None:
            return self._cmd_names
        names = set()
        try:
            from astrbot.core.star.star_handler import star_handlers_registry

            for md in star_handlers_registry:
                for f in getattr(md, "event_filters", None) or []:
                    cmd = getattr(f, "command_name", None)
                    if cmd:
                        names.add(str(cmd).strip().lower())
                    for a in (getattr(f, "alias", None) or []):
                        names.add(str(a).strip().lower())
        except Exception as e:
            _err.hit("_command_names", e, warn=False)
        self._cmd_names = names
        return names

    def _is_command_text(self, text: str) -> bool:
        """消息是不是一条指令（/xx 或已注册的指令名开头）——指令不值得做情绪判读。"""
        t = (text or "").strip()
        if not t:
            return False
        if t.startswith("/"):
            return True
        first = t.split(" ", 1)[0].strip().lower()
        return bool(first) and first in self._command_names()

    def _mood_fail(self):
        """记录判读失败；连续失败达阈值就熔断，冷却随复发次数递增。"""
        self._mood_fails += 1
        n = int(self.cfg.get("mood_fail_max", 5) or 0)
        if n > 0 and self._mood_fails >= n:
            sec = int(self.cfg.get("mood_fail_cooldown", 180) or 180)
            # 反复熔断说明模型/网络持续不稳：第二次起冷却×3（上限 30 分钟）
            trip = int(getattr(self, "_mood_trip", 0) or 0) + 1
            self._mood_trip = trip
            if trip >= 2:
                sec = min(1800, sec * 3)
            self._mood_cool_until = time.time() + sec
            self._mood_fails = 0
            # 取消在飞的判读，避免熔断后还多烧一次超时
            t = getattr(self, "_mood_task", None)
            try:
                if t is not None and not t.done():
                    t.cancel()
            except Exception:
                pass
            logger.info(f"[memgrow] mood 判读连续失败 {n} 次，熔断 {sec} 秒"
                        + ("（已升级冷却）" if trip >= 2 else ""))

    async def _mood_prefetch(self, event) -> None:
        """被 @ 时后台预判，结果放进缓存；on_llm_request 只读缓存，不阻塞。

        命令消息不判读（省 token）；连续失败自动熔断。
        """
        # 影子模式不调用判读模型：只关注入、还照常请求等于“假省钱”
        if bool(self.cfg.get("mood_shadow", False)):
            return
        if self._mood_cool_until and time.time() < self._mood_cool_until:
            return
        try:
            if self._is_command_text(self._msg_text(event)):
                return
        except Exception:
            pass
        key = self._mood_key(event)
        if not key:
            return
        try:
            blk = await self.mood_judge(event)
            if blk:
                self._mood_fails = 0
                self._mood_trip = 0
                self._mood_cache[key] = (blk, time.time())
                self._mood_ready[(self._group_id(event), self._sender(event))] = (blk, time.time())
                if len(self._mood_ready) > 200:
                    newest = sorted(self._mood_ready.items(), key=lambda kv: kv[1][1])[-200:]
                    self._mood_ready = dict(newest)
                if len(self._mood_cache) > 50:
                    old = sorted(self._mood_cache, key=lambda k: self._mood_cache[k][1])[:20]
                    for k in old:
                        self._mood_cache.pop(k, None)
        except Exception as e:
            self._mood_fail()
            _err.hit("mood_prefetch", e, warn=True)

    def ci_hours_ok(self) -> bool:
        h = self._now().hour
        def _hour(v, default):
            try:
                return int(v) if str(v).strip() != "" else default
            except Exception:
                return default
        s = _hour(self.cfg.get("chatin_start_hour", 8), 8)
        e = _hour(self.cfg.get("chatin_end_hour", 24), 24)
        if s <= e:
            return s <= h < e
        return h >= s or h < e

    def _chat_recent(self, sec: float = 120) -> bool:
        return (time.time() - float(getattr(self, "_last_user_ts", 0) or 0)) < sec

    def _note_sender(self, gid: str, uid: str):
        if not gid or not uid:
            return
        if len(self._recent_senders) > 300:
            for k in list(self._recent_senders)[:150]:
                self._recent_senders.pop(k, None)
        lst = self._recent_senders.setdefault(gid, [])
        lst.append((time.time(), uid))
        if len(lst) > 8:
            del lst[:-8]

    def _relevance_score(self, gid: str, text: str, umo: str = ""):
        """本地相关度闸门：这条消息和 bot/当前话题有多相关（0-100，零成本）。

        组件：话题重合（最近 3 个话题词，每个 +20，上限 60）、
        关键词命中（chatin_keywords，命中 +30）、问句形式（+10）。
        只做判断，不改状态；低于 chatin_relevance_threshold 就不接话。
        """
        parts = {}
        sc = 0
        tp = self._topics.get(umo)
        if tp and tp.get("words") and (time.time() - float(tp.get("ts") or 0)) < 1800:
            hits = [w for w in tp["words"] if w in text]
            if hits:
                parts["话题重合"] = hits[:3]
                sc += min(60, len(hits) * 20)
        kw_cfg = str(self.cfg.get("chatin_keywords") or "").strip()
        if kw_cfg:
            matched = [k.strip() for k in kw_cfg.split(",")
                       if k.strip() and k.strip() in text]
            if matched:
                parts["关键词"] = matched[:3]
                sc += 30
        if any(w in text for w in ("?", "？", "怎么", "为什么", "是不是", "怎么办")):
            parts["问句"] = True
            sc += 10
        return min(100, sc), parts

    def _relevance_judge_allowed(self, gid: str, text: str, umo: str) -> bool:
        """灰区判读缓存：消息与已判读过的“相关话题”共享 ≥2 个二字词且在 10 分钟内 → 放行。"""
        try:
            rec = self._rel_cache.get(umo)
            if not rec or time.time() - float(rec.get("ts") or 0) > 600:
                return False
            if float(rec.get("related") or 0) < 0.7:
                return False
            return len(self._bigrams(text) & set(rec.get("words") or [])) >= 2
        except Exception:
            return False

    async def _relevance_judge(self, gid: str, text: str, umo: str):
        """灰区小模型判读（异步，不阻塞接话）：把“这条与 bot 相关吗”交给便宜模型。"""
        if self._rel_busy:
            return
        if time.time() < float(getattr(self, "_rel_cool_until", 0) or 0):
            return
        self._rel_busy = True
        try:
            prov = await self._task_provider("relevance_judge", umo)
            if prov is None:
                return
            raw = await self._llm(
                "relevance_judge",
                f"这条群消息：{text[:200]}\n"
                "它与当前会话话题、以及机器人被期待关注的范围（记忆里的人物/偏好/进行中事项）"
                "有多少关联？只输出 JSON：{\"related\":0.0到1.0}。",
                self._prompt("relevance_judge_sys",
                             "你是相关性判读器，只输出 JSON，不要解释。"),
                timeout=float(self.cfg.get("chatin_relevance_judge_timeout", 8) or 8),
                provider=prov)
            data = self._parse_json(raw) or {}
            related = float(data.get("related") or 0.0)
            self._rel_cache[umo] = {"related": max(0.0, min(1.0, related)),
                                    "words": list(self._bigrams(text)),
                                    "ts": time.time()}
            if len(self._rel_cache) > 50:
                self._rel_cache = dict(list(self._rel_cache.items())[-50:])
            self._rel_fails = 0
        except Exception as e:
            self._rel_fails = int(getattr(self, "_rel_fails", 0) or 0) + 1
            if self._rel_fails >= 5:
                self._rel_cool_until = time.time() + 180
                self._rel_fails = 0
            _err.hit("relevance_judge", e, warn=True)
        finally:
            self._rel_busy = False

    def _addressed_to_bot(self, event, gid: str = "") -> bool:
        """判断消息里的"你"是否指 bot：@别人 / 引用 bot / bot 刚发过言。

        没有任何信号时不认定（避免把"你那边的mc桥"当成对 bot 说的）。
        """
        try:
            mo0 = getattr(event, "message_obj", None)
            chain = getattr(mo0, "message", None) or []
            self_id = str(getattr(mo0, "self_id", "") or "") if mo0 else ""
            if not self_id:
                try:
                    self_id = str(event.get_self_id() or "")
                except Exception:
                    self_id = ""
            ats = []
            for c in chain:
                if c.__class__.__name__ == "At":
                    qq = (getattr(c, "qq", None) or getattr(c, "target", None)
                          or "")
                    ats.append(str(qq))
            if ats:
                others = [a for a in ats if a and self_id and a != self_id]
                if others:
                    return False           # 明确 @ 了别人
                if self_id and all(a == self_id for a in ats if a):
                    return True            # 只 @ 了 bot 本人
            # 引用/回复的是 bot 的消息
            try:
                mo = getattr(event, "message_obj", None)
                quote = getattr(mo, "quote", None) or getattr(mo, "reply", None)
                sender = ""
                for path in (("sender", "user_id"), ("sender_id",)):
                    obj = quote
                    for k in path:
                        obj = getattr(obj, k, None) if obj is not None else None
                    sender = str(obj or "")
                    if sender:
                        break
                if quote is not None and sender and self_id and sender == self_id:
                    return True
            except Exception:
                pass
            # bot 最近 3 分钟在同群发过言，且这条不是 @ 别人
            try:
                last = float((self._last_bot_msg or {}).get(gid) or 0)
                if last and time.time() - last < 180:
                    return True
            except Exception:
                pass
        except Exception:
            pass
        return False

    def _chat_score(self, gid: str, text: str, addressed: bool = False) -> int:
        sc = 0
        if any(w in text for w in ("?", "？", "怎么", "为什么", "是不是",
                                   "有没有", "推荐", "怎么办")):
            sc += 30
        # 只有确认"你"指 bot（@/引用/刚发过言）才加分
        if addressed and ("你" in text or "您" in text):
            sc += 15
        # 关键词留空 = 不过滤，不等于命中：空表不该白拿加分
        kw_cfg = str(self.cfg.get("chatin_keywords") or "").strip()
        if kw_cfg and self.ci_kw_ok(text):
            sc += 20
        rec = self.chat_in.get(gid) or {}
        last = float(rec.get("last") or 0)
        if last and time.time() - last < 300:
            sc -= 25
        elif not last or time.time() - last > 600:
            sc += 20
        if len(text) < 6:
            sc -= 20
        if len(text) > 200:
            sc -= 20
        return max(0, min(100, sc))

    def _social_ok(self, gid: str, text: str) -> bool:
        if len(text) > 300:
            return False
        if text.count("!") + text.count("！") >= 3:
            return False
        if any(w in text for w in ("傻子", "傻逼", "傻X", "滚开", "滚蛋", "滚你",
                                   "闭嘴", "妈的", "操你")):
            return False
        hist = list(self._recent_senders.get(gid) or [])
        if hist:
            hist = hist[:-1]                 # 不含当前这条
        now = time.time()
        recent = [(t, u) for t, u in hist if now - t < 120][-3:]
        if len(recent) >= 3:
            us = {u for _, u in recent}
            gap = now - float(recent[-1][0])
            if len(us) <= 2 and gap < 60:
                return False                  # 两人快速对话，别插嘴
        return True

    def ci_group_ok(self, gid: str) -> bool:
        raw = str(self.cfg.get("chatin_groups") or "").strip()
        if not raw:
            return False            # 留空=不接话，必须显式填群号
        return gid in {x.strip() for x in raw.split(",") if x.strip()}

    def ci_kw_ok(self, text: str) -> bool:
        raw = str(self.cfg.get("chatin_keywords") or "").strip()
        if not raw:
            return True
        return any(k.strip() in text for k in raw.split(",") if k.strip())

    def _ci_override(self, gid: str) -> dict:
        ov = self._ci_overrides()
        return ov.get(gid, {}) if gid else {}

    def ci_slot_ok(self, gid: str) -> bool:
        rec = self.chat_in.get(gid) or {}
        ov = self._ci_override(gid)
        cd = float(ov.get("cooldown", self.cfg.get("chatin_cooldown", 15)) or 0) * 60
        if cd and rec.get("last") and (time.time() - float(rec["last"])) < cd:
            return False
        today = self._day()
        if rec.get("day") != today:
            rec = {"last": rec.get("last", 0), "day": today, "count": 0}
            self.chat_in[gid] = rec
        limit = int(ov.get("daily", self.cfg.get("chatin_daily", 8)) or 0)
        return not (limit and int(rec.get("count", 0)) >= limit)

    def ci_mark(self, gid: str):
        rec = self.chat_in.get(gid) or {}
        today = self._day()
        if rec.get("day") != today:
            rec = {"day": today, "count": 0}
        rec["last"] = time.time()
        rec["count"] = int(rec.get("count", 0)) + 1
        self.chat_in[gid] = rec
        self._save_state_soon()

    def _compact_blanklines(self, text: str) -> str:
        """发送前压缩空行：段落之间只留一个换行，代码块原样保留。"""
        try:
            if not text or "```" in text:
                return text
            text = re.sub(r"[ \t]+\n", "\n", text)
            text = re.sub(r"\n{2,}", "\n", text)
            return text.strip()
        except Exception:
            return text

    def _strip_repeat(self, text: str, prev):
        try:
            if not prev:
                return text
            ptext, pts = prev
            if not ptext or time.time() - float(pts) > 900:
                return text
            cand = text
            for n in (6, 5, 4, 3):
                if len(cand) > n + 8 and len(ptext) >= n and cand[:n] == ptext[:n]:
                    cand = cand[n:].lstrip("，,、；;：: \t")
                    break
            for n in (5, 4, 3):
                if len(cand) > n + 8 and len(ptext) >= n and cand[-n:] == ptext[-n:]:
                    cand = cand[:-n].rstrip("，,、；;：: \t")
                    break
            return cand or text
        except Exception:
            return text
