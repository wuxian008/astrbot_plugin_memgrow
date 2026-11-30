# -*- coding: utf-8 -*-
"""情绪判读引擎（CacheFirst 的一部分，由 main.py 混入）。

函数化设计：判读（mood_judge）→ 记录（mood_record）→ 查询（mood_recent_text /
mood_day_summary）→ 规则引擎（mood_rules / mood_care_check / mood_care_hint），
每个函数一个职责、可单测；情绪反应是数据驱动的规则表，不是写死的 if。
"""

import asyncio
import json
import time
from astrbot.api import logger
from .core import _err


class MoodMixin:
    _MOOD_DIST = {
        ("开心", "生气"): 3, ("开心", "低落"): 2, ("开心", "焦虑"): 2, ("开心", "中性"): 1,
        ("生气", "低落"): 2, ("生气", "焦虑"): 1, ("生气", "中性"): 2,
        ("低落", "焦虑"): 2, ("低落", "中性"): 1, ("焦虑", "中性"): 1,
    }
    # 默认规则键必须 ⊆ mood_emotions 判读词表（check.py 有静态断言），
    # 避免出现「规则永远不命中」的错位
    _MOOD_RULES_DEFAULT = {
        "生气": {"care": True, "hint": "对方在生气，回应温和简短，别讲道理。"},
        "低落": {"care": True, "hint": "对方情绪低落，先接住情绪再说事。"},
        "焦虑": {"care": True, "hint": "对方很焦虑，给具体可执行的小建议。"},
    }

    def _mood_dist(self, a, b) -> int:
        if not a or not b or a == b:
            return 0
        return self._MOOD_DIST.get((a, b)) or self._MOOD_DIST.get((b, a)) or 1

    def mood_record(self, uid: str, emotion: str):
        """情绪时间线：每人最近 20 条，总人数 50 封顶（纯记录，不改变行为）。"""
        try:
            if not uid or not emotion:
                return
            tl = self._mood_timeline.get(uid, [])
            tl.append({"e": str(emotion)[:10], "ts": time.time()})
            self._mood_timeline[uid] = tl[-20:]
            if len(self._mood_timeline) > 50:
                keys = list(self._mood_timeline.keys())
                for k in keys[:-50]:
                    self._mood_timeline.pop(k, None)
        except Exception:
            pass

    def mood_recent_text(self, uid: str) -> str:
        tl = (self._mood_timeline or {}).get(uid, [])
        return " → ".join(str(x.get("e") or "") for x in tl[-5:]) if tl else ""

    def mood_day_summary(self, day: str) -> str:
        """某天的情绪汇总（日记标注用），如「开心×2；低落×1」。"""
        try:
            from datetime import datetime as _dt
            d0 = _dt.strptime(day, "%Y-%m-%d").replace(tzinfo=self._tz()).timestamp()
            d1 = d0 + 86400
            cnt = {}
            for _uid, tl in (self._mood_timeline or {}).items():
                for it in tl:
                    if d0 <= float(it.get("ts") or 0) < d1:
                        e = it.get("e") or ""
                        if e:
                            cnt[e] = cnt.get(e, 0) + 1
            return "；".join(f"{k}×{v}" for k, v in
                             sorted(cnt.items(), key=lambda kv: -kv[1]))
        except Exception:
            return ""

    def mood_judge_sys(self) -> str:
        """判读 system prompt：情绪枚举来自 mood_emotions 配置（与规则键可同步扩展）。"""
        emo_list = "|".join(
            e.strip() for e in str(self.cfg.get("mood_emotions")
                                   or "开心,生气,低落,焦虑,中性").replace("，", ",").split(",")
            if e.strip())
        return (
            "你是对话语境判读器。只输出 JSON，不要解释、不要代码块。格式："
            '{"behavior":"提问|吐槽|玩笑|命令|闲聊","tone":"平和|阴阳|急|撒娇",'
            f'"emotion":"{emo_list}","intent":"想要答案|想要安慰|想被怼|只是@",'
            '"confidence":0.0,"note":""}。confidence 是你对判断的把握，看不清就降低，不要猜；'
            "上下文情绪前后矛盾或波动大时，把 confidence 降到 0.5 以下，并在 note 用一句话说明。"
        )

    def mood_rules(self) -> dict:
        """情绪→行为规则表：mood_rules 配置覆盖内置默认（负面情绪集）。"""
        try:
            raw = str(self.cfg.get("mood_rules") or "").strip()
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    out = dict(self._MOOD_RULES_DEFAULT)
                    out.update({str(k): dict(v) if isinstance(v, dict) else {}
                                for k, v in data.items()})
                    return out
        except Exception:
            pass
        return dict(self._MOOD_RULES_DEFAULT)

    def mood_care_check(self, gid: str, uid: str, emotion: str) -> bool:
        """温和反应门控：开启且命中 care 规则、连续 mood_care_streak 次 → 触发一次。"""
        if not bool(self.cfg.get("mood_care_enable", False)):
            return False
        try:
            rule = self.mood_rules().get(emotion)
            if not rule or not bool(rule.get("care")):
                self._mood_neg.pop(f"{gid}:{uid}", None)
                return False
            key = f"{gid}:{uid}"
            streak = int(self.cfg.get("mood_care_streak", 2) or 2)
            n = int(self._mood_neg.get(key, 0) or 0) + 1
            self._mood_neg[key] = n
            if n >= streak:
                self._mood_neg[key] = 0
                return True
            # 容量上限：热闹群长期跑时防计数表无限增长
            if len(self._mood_neg) > 500:
                for k in list(self._mood_neg.keys())[:200]:
                    self._mood_neg.pop(k, None)
            return False
        except Exception:
            return False

    def mood_care_hint(self) -> str:
        return str(getattr(self, "_care_hint", "")
                   or "对方情绪需要照顾，回应温和简短。")

    def mood_why_text(self, uid: str) -> str:
        """最近判读明细（/mood_why 用）。"""
        try:
            last = None
            for k, v in (self._mood_last or {}).items():
                if k.endswith(f":{uid}"):
                    last = v
                    break
            lines = []
            if last:
                lines.append("最近判读：情绪 " + str(last.get("emotion") or "?")
                             + " 置信度 " + f"{float(last.get('conf') or 0):.2f}"
                             + (("，备注：" + str(last.get("note"))) if last.get("note") else ""))
            else:
                lines.append("最近没有判读记录（mood_enable 开启且被 @ 后才有）。")
            recent = self.mood_recent_text(uid)
            if recent:
                lines.append("情绪时间线：" + recent)
            lines.append("温和反应：" + ("开" if bool(self.cfg.get("mood_care_enable", False))
                                        else "关")
                         + f"（连续 {int(self.cfg.get('mood_care_streak', 2) or 2)} 次触发）")
            return "\n".join(lines)
        except Exception:
            return "判读明细读取失败。"

    async def _cmd_mood_why(self, event, arg: str = ""):
        if not self._cmd_allowed(event, "mood_why"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        a = (arg or "").strip()
        uid = a if a.isdigit() else self._sender(event)
        yield event.plain_result(self.mood_why_text(uid))

    async def mood_judge(self, event) -> str:
        # 熔断期间直接返回，避免并发路径再打一次超时调用
        if getattr(self, "_mood_cool_until", 0) and time.time() < self._mood_cool_until:
            return ""
        """只给行为/语气/情绪/意图的客观判读，让主模型自己决定怎么回。

        双保险：A 让判读模型自评置信度/备注；B 用历史判读检测情绪突变。
        取更保守的置信度；低置信不写历史；shadow 模式只记日志不注入。
        """
        if not bool(self.cfg.get("mood_enable", False)):
            return ""
        try:
            if not event.is_wake_up():
                return ""
        except Exception:
            return ""
        try:
            text = self._msg_text(event)
            if len(text) < int(self.cfg.get("mood_min_chars", 2) or 2):
                return ""
            gid = self._group_id(event)
            uid = self._sender(event)
            prov = await self._task_provider(
                "mood", getattr(event, "unified_msg_origin", None))
            if prov is None:
                return ""
            rounds = int(self.cfg.get("mood_history_rounds", 6) or 6)
            maxc = int(self.cfg.get("mood_max_chars", 1200) or 1200)
            convo = []
            umo_m = getattr(event, "unified_msg_origin", "") or ""
            buf = [x for x in (self._mood_buf or [])
                   if not umo_m or not x.get("umo") or x.get("umo") == umo_m][-rounds:]
            for x in buf:
                if x.get("u"):
                    convo.append(f"用户: {x['u']}")
                if x.get("b"):
                    convo.append(f"bot: {x['b']}")
            convo.append(f"用户: {text}")
            body = "\n".join(convo)[-maxc:]
            sys_p = self.mood_judge_sys()
            raw = await self._llm(
                "mood", f"<对话>\n{body}\n</对话>\n判读最后一条用户消息。",
                self._prompt("mood", sys_p),
                timeout=float(self.cfg.get("mood_timeout", 12) or 12), provider=prov)
            data = self._parse_json(raw)
            if not data:
                return ""
            self._mood_fails = 0
            conf = float(data.get("confidence") or 0.0)
            note = str(data.get("note") or "").strip()[:60]
            emotion = str(data.get("emotion") or "").strip()

            # ---- B：和历史判读对比，检测情绪突变 ----
            key = ""
            try:
                gid = self._group_id(event)
                uid = self._sender(event)
                key = f"{gid}:{uid}" if gid else ""
                prev = self._mood_hist.get(key) if key else None
                if prev:
                    dist = self._mood_dist(prev.get("emotion"), emotion)
                    if dist >= int(self.cfg.get("mood_shift_distance", 2) or 2):
                        conf = max(0.0, conf - float(self.cfg.get("mood_shift_penalty", 0.3) or 0.3))
                        note = note or f"和上一轮情绪（{prev.get('emotion')}）差异较大，可能不准"
                        logger.info(f"[memgrow] 判读情绪突变：{prev.get('emotion')} -> {emotion}")
            except Exception as e:
                logger.warning(f"[memgrow] 判读历史对比失败：{e!r}")

            # ---- 只有置信度够高才写历史，避免低质量判读污染下一轮 ----
            if key and emotion and conf >= float(self.cfg.get("mood_conf_hist", 0.5) or 0.5):
                self._mood_hist[key] = {"emotion": emotion, "ts": time.time()}
                if len(self._mood_hist) > 200:
                    old = sorted(self._mood_hist, key=lambda k: self._mood_hist[k].get("ts", 0))[:50]
                    for k in old:
                        self._mood_hist.pop(k, None)

            # ---- 情绪时间线 + 温和反应门控 ----
            try:
                self.mood_record(uid, emotion)
                # 最近判读快照（/mood_why 调试用）
                if key and emotion:
                    self._mood_last[key] = {"emotion": emotion, "conf": conf,
                                            "note": note, "ts": time.time()}
                    if len(self._mood_last) > 200:
                        old = sorted(self._mood_last,
                                     key=lambda k: self._mood_last[k].get("ts", 0))[:50]
                        for k in old:
                            self._mood_last.pop(k, None)
                if not bool(self.cfg.get("mood_shadow", False)) \
                        and self.mood_care_check(gid, uid, emotion):
                    rule = self.mood_rules().get(emotion) or {}
                    self._care_uid = uid
                    self._care_umo = getattr(event, "unified_msg_origin", "") or ""
                    self._care_hint = str(rule.get("hint")
                                          or "对方情绪需要照顾，回应温和简短。")
            except Exception as e:
                _err.hit("mood_care", e, warn=False)

            # ---- 分档：正常 / 偏低 / 不注入 ----
            normal = float(self.cfg.get("mood_confidence", 0.7) or 0.7)
            floor = float(self.cfg.get("mood_min_inject", 0.4) or 0.4)
            if conf < floor:
                logger.debug(f"[memgrow] 判读置信度过低（{conf:.2f}），不注入")
                return ""
            block = (
                f"<reading>行为：{data.get('behavior', '')} 语气：{data.get('tone', '')} "
                f"情绪：{emotion} 意图：{data.get('intent', '')}\n"
                f"置信度：{conf:.2f}" + ("" if conf >= normal else "（偏低，可能不准）")
            )
            if note:
                block += f"\n备注：{note}"
            block += "</reading>\n（客观判读，仅供参考；怎么回复由你决定）"
            if bool(self.cfg.get("mood_shadow", False)):
                logger.info(f"[memgrow] shadow 判读：{block.splitlines()[0]}")
                return ""
            return block
        except asyncio.TimeoutError:
            logger.info("[memgrow] 判读超时，跳过")
            self._mood_fail()
            return ""
        except Exception as e:
            _err.hit("mood_judge", e, warn=True)
            self._mood_fail()
            return ""

