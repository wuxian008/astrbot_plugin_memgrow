# -*- coding: utf-8 -*-
"""人格补丁 / 风格 / 进化提取（CacheFirst 的一部分，由 main.py 混入）。"""

import asyncio
import difflib
import json
import os
import re
import time
from datetime import timedelta
from .base import logger

from . import paths as P
from .base import _err

class PersonaMixin:
    def _compose_patch(self) -> str:
        parts = []
        for k in self._FIELD_ORDER:
            v = str(self.p_fields.get(k) or "").strip()
            if v:
                parts.append(v)
        text = "\n".join(parts).strip()
        return text[: int(self.cfg.get("persona_max_chars", 400) or 400)]

    def _save_persona_version(self, reason: str):
        if not self.store:
            return
        try:
            keep = int(self.cfg.get("persona_version_keep", 100) or 100)
            self.store.add_persona(self.patch, self.p_fields, reason, keep)
        except Exception as e:
            logger.warning(f"[memgrow] 写入人格版本失败：{e!r}")

    def _restore_persona_from_handoff(self, ep) -> bool:
        """交接日记里带了人格快照：仅在当前人格为空时恢复，避免覆盖现有人格。"""
        try:
            if self.patch or not bool(self.cfg.get("persona_enable", True)):
                return False
            data = json.loads(str(ep.get("data") or "{}"))
            patch = str(data.get("persona") or "").strip()
            if len(patch) < 4:
                return False
            fields = data.get("p_fields")
            self.p_fields = dict(fields) if isinstance(fields, dict) else {"custom": patch}
            self.patch = patch[: int(self.cfg.get("persona_max_chars", 400) or 400)]
            self.p_last = time.time()
            self._save_persona_version("handoff restore")
            self._save_state()
            logger.info(f"[memgrow] 已从交接日记恢复人格（{len(self.patch)} 字）")
            return True
        except Exception as e:
            logger.warning(f"[memgrow] 交接人格恢复失败：{e!r}")
            return False

    def p_diff(self, a: str, b: str) -> float:
        if not a and not b:
            return 0.0
        return 1.0 - difflib.SequenceMatcher(None, a, b).ratio()

    def p_merge_intents(self, items) -> int:
        """合并人设意图：去重 + 同义加权 + 数量上限（0=不限）。"""
        if not bool(self.cfg.get("persona_intent_enable", True)):
            return 0
        added = 0
        for it in items or []:
            t = str(it.get("text") if isinstance(it, dict) else it).strip()
            if not (4 <= len(t) <= 60):
                continue
            dup = next((x for x in self.p_intents
                        if t == x["text"] or t in x["text"] or x["text"] in t), None)
            if dup:
                dup["w"] = min(3.0, float(dup.get("w") or 1.0) + 0.2)
                dup["ts"] = time.time()
                continue
            self.p_intents.append({"text": t, "w": 1.0, "ts": time.time()})
            added += 1
        cap = int(self.cfg.get("persona_intent_max", 8) or 0)
        if cap > 0 and len(self.p_intents) > cap:
            self.p_intents.sort(key=lambda x: float(x.get("w") or 1.0))
            self.p_intents = self.p_intents[-cap:]
        if added:
            self._save_state()
        return added

    def p_intent_text(self, max_chars: int = 120) -> str:
        """取权重最高的几条意图，拼成一行。"""
        if not self.p_intents:
            return ""
        decay = float(self.cfg.get("persona_intent_decay", 0.012) or 0)
        def w(x):
            days = max(0.0, (time.time() - float(x.get("ts") or time.time())) / 86400)
            return float(x.get("w") or 1.0) * (2.718281828 ** (-decay * days))
        top = sorted(self.p_intents, key=w, reverse=True)[:5]
        out, used = [], 0
        for x in top:
            t = str(x.get("text") or "")
            if used + len(t) + 2 > max_chars:
                break
            out.append(t)
            used += len(t) + 2
        return "；".join(out)

    def persona_reminder(self) -> str:
        """每天第一轮注入一次人设摘要（后缀、临时、不进历史）。"""
        if not bool(self.cfg.get("persona_daily_reminder", True)):
            return ""
        today = self._day()
        if self.reminder_day == today:
            return ""
        body = (self.patch or "").strip()[: int(self.cfg.get("persona_reminder_chars", 200) or 200)]
        intents = self.p_intent_text(120)
        if not body and not intents:
            return ""
        self.reminder_day = today
        self._save_state()
        parts = [body] if body else []
        if intents:
            parts.append(f"近期倾向：{intents}")
        return "<persona_today>" + "\n".join(parts) + "</persona_today>"

    def _persona_hist_limit(self) -> int:
        """保留历史版本数：0/负数 = 不截断（与 schema 的 0=无限制 一致）。"""
        try:
            return int(self.cfg.get("persona_history", 5))
        except Exception:
            return 5

    def p_push_history(self, text: str, note: str):
        if not text:
            return
        self.p_history.append({"text": text, "ts": time.time(), "note": note})
        limit = self._persona_hist_limit()
        if limit > 0 and len(self.p_history) > limit:
            self.p_history = self.p_history[-limit:]

    def p_apply(self, cand: str) -> bool:
        try:
            cand = (cand or "").strip()
            if not cand:
                return False
            cand = cand[: int(self.cfg.get("persona_max_chars", 400) or 400)]
            rate = self.p_diff(self.patch, cand) * 100.0
            thr = self._cfg_f("persona_threshold", 10)
            self.p_cand = cand
            # 模型判断模式：先过硬下限，再交给模型决定 keep/replace/merge
            if bool(self.cfg.get("persona_judge_enable", True)):
                floor = self._cfg_f("persona_judge_min_diff", 3)
                if rate < floor:
                    logger.info(f"[memgrow] 人格候选变化 {rate:.1f}% < {floor:.0f}%，丢弃")
                    self.p_rounds = 0
                    self._save_state()
                    return False
                if self._busy_persona_judge:
                    return False
                self._busy_persona_judge = True
                self._spawn(self._p_judge_apply(cand, rate))
                return False
            if rate < thr:
                logger.info(f"[memgrow] 人格候选变化 {rate:.1f}% < {thr:.0f}%，丢弃")
                self.p_rounds = 0
                self._save_state()
                return False
            self.p_push_history(self.patch, f"被变化 {rate:.1f}% 的候选替换")
            self.p_fields = dict(self.p_fields or {})
            self.p_fields["custom"] = cand
            self.patch = self._compose_patch()
            self.p_last = time.time()
            self.p_rounds = 0
            self._save_persona_version(f"候选替换 {rate:.1f}%")
            self._save_state()
            self._log_event(f"人格补丁已更新（变化 {rate:.1f}%）")
            logger.info(f"[memgrow] 人格补丁已更新（变化 {rate:.1f}%）")
            return True
        except Exception as e:
            logger.warning(f"[memgrow] 人格应用失败：{e!r}")
            return False

    async def _p_judge_apply(self, cand: str, rate: float) -> None:
        """让模型审核人格候选：keep / replace / merge；高风险不自动应用。"""
        try:
            prov = await self._task_provider("persona_judge", None)
            if prov is None:
                return
            hist = ("\n".join(str(x.get("text") or "") for x in self.p_history[-2:])
                    if self.p_history else "（无）")
            sys_p = (
                "你是人格变更审核器。只输出 JSON，不要解释、不要代码块。格式："
                '{"decision":"keep|replace|merge","patch":"合并后的完整人格（replace/merge 时必填）","reason":"一句话理由"}。'
                "只有候选确实带来更好的长期相处方式时才改；改动要有依据，不要为了改而改。"
            )
            prompt = (
                f"<现有人格>\n{self.patch}\n</现有人格>\n"
                f"<候选>\n{cand}\n</候选>\n"
                f"<最近版本>\n{hist}\n</最近版本>\n审核。"
            )
            raw = await self._llm(
                "persona_judge", self._prompt("persona_judge", prompt),
                self._prompt("persona_judge_sys", sys_p),
                timeout=float(self.cfg.get("persona_judge_timeout", 8) or 8),
                provider=prov)
            data = self._parse_json(raw)
            if not data:
                return
            decision = str(data.get("decision") or "keep").strip().lower()
            if decision not in ("keep", "replace", "merge"):
                decision = "keep"
            reason = str(data.get("reason") or "").strip()[:80]
            new_patch = str(data.get("patch") or "").strip()[: int(self.cfg.get("persona_max_chars", 400) or 400)]
            # 高风险：长度暴涨 / 敏感词，强制 keep
            risk = ""
            growth = float(self.cfg.get("persona_judge_max_growth", 1.5) or 1.5)
            if new_patch and self.patch and len(new_patch) > len(self.patch) * growth:
                risk = "长度暴涨"
            if new_patch and any(w in new_patch for w in ("骂", "辱", "攻击", "歧视", "违法", "色情")):
                risk = "敏感内容"
            if risk:
                logger.warning(f"[memgrow] 人格判断命中风险（{risk}），不自动应用：{reason}")
                decision = "keep"
            if bool(self.cfg.get("persona_judge_shadow", False)):
                logger.info(f"[memgrow] shadow 人格判断：{decision} | {reason} | 变化 {rate:.1f}%")
                return
            if decision == "keep" or not new_patch:
                logger.info(f"[memgrow] 人格判断保留原样：{reason}")
                return
            self.p_push_history(self.patch, f"模型{decision}：{reason}"[:60])
            self.p_fields = dict(self.p_fields or {})
            self.p_fields["custom"] = new_patch
            self.patch = self._compose_patch()
            self.p_last = time.time()
            self.p_rounds = 0
            self._save_persona_version(f"模型{decision}：{reason}"[:60])
            self._save_state()
            logger.info(f"[memgrow] 人格已{decision}（{rate:.1f}%）：{reason}")
        except asyncio.TimeoutError:
            logger.info("[memgrow] 人格判断超时，跳过")
        except Exception as e:
            logger.warning(f"[memgrow] 人格判断失败：{e!r}")
        finally:
            self._busy_persona_judge = False

    def p_poll_candidate(self):
        """检查外部候选文件（由进化模块写入）。"""
        if not bool(self.cfg.get("persona_external_candidate", True)):
            return
        try:
            if not os.path.exists(P.candidate):
                return
            mt = os.path.getmtime(P.candidate)
            if mt <= self.p_cand_mtime:
                return
            self.p_cand_mtime = mt
            with open(P.candidate, "r", encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                logger.info("[memgrow] 检测到新的人格候选")
                self.p_apply(text)
        except Exception as e:
            _err.hit("p_poll_candidate", e, warn=True)

    def p_due(self) -> bool:
        if time.time() < self.persona_backoff_until:
            return False
        if self.p_rounds < int(self.cfg.get("evo_rounds", 40) or 0):
            return False
        if self.p_last and (time.time() - self.p_last) < float(self.cfg.get("evo_hours", 24) or 24) * 3600:
            return False
        return True

    async def p_generate(self, event=None):
        if self._busy_persona:
            return
        self._busy_persona = True
        self.p_rounds = 0
        try:
            prov = await self._task_provider(
                "persona_gen", getattr(event, "unified_msg_origin", None))
            if prov is None:
                return
            max_chars = int(self.cfg.get("persona_max_chars", 400) or 400)
            prompt = (
                f"<已有补丁>\n{self.patch or '（无）'}\n</已有补丁>\n"
                f"<最近消息>\n{self._msg_text(event)[:600]}\n</最近消息>\n"
                f"输出更新后的补充规则（不超过 {max_chars} 字，无变化则输出空）。"
            )
            text = await self._llm(
                "persona_gen", self._prompt("persona_gen", prompt),
                self._prompt("persona_gen_sys", "你是人格设定维护器，只输出补充规则，不解释。"),
                timeout=30, provider=prov)
            self.p_apply(text)
        except Exception as e:
            self.persona_backoff_until = time.time() + 600
            logger.warning(f"[memgrow] 人格生成失败（10 分钟内不再重试）：{e!r}")
        finally:
            self._busy_persona = False

    def evo_due(self) -> bool:
        if time.time() < self.evo_backoff_until:
            return False
        if self.evo_rounds < int(self.cfg.get("evo_rounds", 40) or 0):
            return False
        if self.evo_last and (time.time() - self.evo_last) < float(self.cfg.get("evo_hours", 24) or 24) * 3600:
            return False
        return True

    async def evo_extract(self, umo: str = None):
        if self._busy_evo:
            return
        self._busy_evo = True
        self.evo_rounds = 0        # 先清零：无论成败都不立刻重试
        try:
            prov = await self._task_provider("evo", umo)
            if prov is None:
                return
            eps = []
            if bool(self.cfg.get("evo_from_episode", True)) and self.store:
                eps = self.store.episodes_since(
                    self._day(self._now() - timedelta(days=7)), limit=10)
            default_uid = ""
            default_umo = ""
            role_known = True
            if eps:
                chunks = []
                _uids, _umos = set(), set()
                for e in eps:
                    _day = str(e.get("day") or "")
                    _turns = self._day_turns(_day) if _day else []
                    if _turns:
                        _turns = _turns[-40:]
                        chunks.append(f"[{_day}]" + self._turns_text(_turns))
                        _uids.update(str(t.get("uid") or "") for t in _turns if t.get("uid"))
                        _umos.update(str(t.get("umo") or "") for t in _turns if t.get("umo"))
                    else:
                        # 只有摘要时无法可靠判断“谁说的”，只供人格观察，不抽事实
                        role_known = False
                        chunks.append(
                            f"[{_day}][角色不明的摘要，不要据此抽取事实] "
                            f"{e.get('summary') or ''}")
                convo = "\n".join(chunks)
                default_scope = ("group" if all(
                    str(e.get("scope") or "").startswith("群") for e in eps) else "private")
                if len(_uids) == 1:
                    default_uid = next(iter(_uids))
                if len(_umos) == 1:
                    default_umo = next(iter(_umos))
            else:
                recent = self.buffer[-40:]
                convo = "\n".join(
                    f"[{'群' if x.get('s') == 'group' else '私聊'}] 用户: {x['u']}\nbot: {x['b']}"
                    for x in recent)
                default_scope = ("private" if any(x.get("s") != "group" for x in recent)
                                 else "group")
                uids = {str(x.get("uid") or "") for x in recent if x.get("uid")}
                default_uid = next(iter(uids)) if len(uids) == 1 else ""
                umos = {str(x.get("umo") or "") for x in recent if x.get("umo")}
                default_umo = next(iter(umos)) if len(umos) == 1 else ""
            if len(convo.strip()) < 20:
                return
            sys_prompt = (
                "你是信息提取器，只输出 JSON，不要解释、不要代码块。格式："
                '{"facts":[{"text":"用户...","speaker":"user","quote":"对话原文片段",'
                '"kind":"preference|fact|event","scope":"group|private",'
                '"conf":0.0到1.0}],'
                '"persona_intents":["..."],"persona_patch":"..."}。'
                "只提取用户明确说过/做过的事实，text 必须以“用户”开头，"
                "写清是谁说的；bot 的话只当上下文，不要提取成用户事实。"
                "每条事实必须带 speaker（只能是 user）和 quote（对话里真实出现的原文片段）；"
                "无法确定说话人或 quote 对不上就跳过，宁可不记。"
                "facts 最多 6 条，每条 6-80 字；scope 按该条对话前的 [群]/[私聊] 标注填写；"
                "conf 是你对该事实的把握，不确定就给低分（低于 0.45 默认不会被召回）；"
                "persona_intents 是 0-3 条"
                "对性格/偏好的新观察，每条 6-30 字；persona_patch 不超过 300 字，"
                "没有就输出空字符串。"
            )
            text = await self._llm(
                "evo", self._prompt("evo", f"<对话>\n{convo}\n</对话>\n请提取。"),
                self._prompt("evo_sys", sys_prompt),
                timeout=float(self.cfg.get("evo_llm_timeout", 45) or 45),
                provider=prov, attempts=2)
            data = self._parse_json(text)
            if not data:
                logger.warning(
                    "[memgrow] 进化提取返回空/非 JSON，本轮不落库"
                    f"（模型返回 {len(text or '')} 字）")
                return
            items = []
            if role_known:
                _flat = re.sub(r"\s+", "", convo)
                for it in data.get("facts") or []:
                    if not isinstance(it, dict):
                        continue
                    speaker = str(it.get("speaker") or "").strip().lower()
                    if speaker != "user":
                        continue   # bot 的话不能当用户事实
                    quote = re.sub(r"\s+", "", str(it.get("quote") or ""))
                    if not quote or quote not in _flat:
                        continue   # 没有原文依据，宁可不记
                    text = str(it.get("text") or "").strip()
                    if not text.startswith("用户"):
                        text = "用户" + text
                    sc = str(it.get("scope") or "").strip().lower()
                    if sc not in ("group", "private"):
                        sc = default_scope
                    try:
                        conf = 1.0 if it.get("conf") is None else min(
                            1.0, max(0.0, float(it.get("conf") or 0)))
                    except Exception:
                        conf = 1.0
                    items.append({"text": text, "kind": it.get("kind"),
                                  "scope": sc, "conf": conf,
                                  "speaker": "user", "quote": str(it.get("quote") or ""),
                                  "verified": 1 if quote else 0})
            added = self._merge_facts(items, uid=default_uid, umo=default_umo)
            self.p_merge_intents(data.get("persona_intents") or [])
            patch = (data.get("persona_patch") or "").strip()
            if patch:
                try:
                    tmp = P.candidate + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.write(patch)
                    os.replace(tmp, P.candidate)
                except Exception as e:
                    logger.warning(f"[memgrow] 写候选失败：{e!r}")
            self.evo_rounds = 0
            self.evo_last = time.time()
            self._save_facts()
            self._log_event(f"进化提取 {added} 条事实")
            logger.info(f"[memgrow] 进化提取完成：新增 {added} 条事实")
        except Exception as e:
            self.evo_backoff_until = time.time() + 600
            logger.warning(f"[memgrow] 进化提取失败（10 分钟内不再重试）：{e!r}")
        finally:
            self._busy_evo = False

    def _style_candidates(self):
        cands = [x for x in self.p_intents if float(x.get("w") or 0) >= 1.55]
        cands.sort(key=lambda x: float(x.get("w") or 0), reverse=True)
        out = []
        for x in cands:
            t = str(x.get("text") or "").strip()
            if t and t not in out:
                out.append(t)
        return out[:6]

    def _style_from_intents(self) -> str:
        chosen = []
        for t in self._style_candidates():
            if any(self._opposite(t, c) for c in chosen):
                continue          # 互斥的观察只保留权重更高的那条
            chosen.append(t)
            if len(chosen) >= 3:
                break
        return "；".join(chosen)[:150]

    def _style_looks_grounded(self, style: str, cands) -> bool:
        """护栏：模型输出的每一条都必须能在候选里找到依据。"""
        if not style or len(style) > 150:
            return False
        segs = [s.strip(" 。.!！") for s in re.split(r"[；;\n]+", style) if s.strip()]
        if not segs:
            return False
        for seg in segs:
            if not any(seg in c or c in seg or self._fact_sim(seg, c) >= 0.5
                       for c in cands):
                return False
        return True

    async def _style_judge(self, current: str, cands) -> str:
        try:
            prov = await self._task_provider("style_judge", None)
        except Exception:
            prov = None
        if prov is None:
            return ""
        eps = []
        if self.store:
            eps = self.store.episodes_since(
                self._day(self._now() - timedelta(days=3)), limit=3)
        ctx = "\n".join(f"- {str(e.get('summary') or '')[:120]}" for e in eps) or "（无）"
        prompt = (
            f"<当前风格>\n{current or '（空）'}\n</当前风格>\n"
            "<候选观察>\n" + "\n".join(f"- {c}" for c in cands) + "\n</候选观察>\n"
            f"<最近日记>\n{ctx}\n</最近日记>\n"
            "从候选里挑选或合并出不超过 3 条、合计 150 字以内的长期风格；"
            "只输出 JSON，不要解释：{\"style\":\"...\",\"drop\":[\"...\"],\"reason\":\"...\"}。"
            "不要加入候选里没有的内容。"
        )
        raw = await self._llm(
            "style_judge", self._prompt("style_judge", prompt),
            self._prompt("style_judge_sys", "你是人格风格审核器，只输出 JSON。"),
            timeout=float(self.cfg.get("persona_style_judge_timeout", 10) or 10),
            provider=prov)
        data = self._parse_json(raw) or {}
        return str(data.get("style") or "").strip()

    async def _maybe_update_style(self, now) -> bool:
        """每天最多更新一次 style；judge 模式先本地筛选，再让模型做选择题。"""
        if not bool(self.cfg.get("persona_style_auto", True)):
            return False
        if self.style_source == "manual":
            return False          # 手动改过的 style 不被自动覆盖
        today = self._day(now)
        if self.style_day == today:
            return False
        cands = self._style_candidates()
        local = self._style_from_intents()
        if not local:
            return False          # 没有足够证据：不锁定今天，等后续证据
        current = str(self.p_fields.get("style") or "")
        mode = str(self.cfg.get("persona_style_mode") or "judge").strip().lower()
        style = local
        if mode in ("judge", "judge_shadow") and local != current and cands:
            judged = ""
            try:
                judged = await self._style_judge(current, cands)
            except asyncio.TimeoutError:
                logger.info("[memgrow] style 审核超时，回退本地")
            except Exception as e:
                logger.warning(f"[memgrow] style 审核失败，回退本地：{e!r}")
            if judged and not self._style_looks_grounded(judged, cands):
                logger.warning(f"[memgrow] style 审核输出无依据，回退本地：{judged[:60]!r}")
                judged = ""
            if mode == "judge_shadow":
                logger.info(f"[memgrow] style 影子：本地={local!r} 模型={judged or '（未通过）'!r}")
                self.style_day = today
                self._save_state()
                return False
            if judged:
                style = judged
        if style == current:
            self.style_day = today
            return False
        self.p_fields = dict(self.p_fields or {})
        self.p_fields["style"] = style
        self.style_source = "auto"
        self.patch = self._compose_patch()
        self._save_persona_version("style " + ("judge" if style != local else "auto"))
        self._save_state()
        self._log_event(f"人格 style 已更新（{len(style)} 字）")
        logger.info(f"[memgrow] 已更新 style（{len(style)} 字，模式 {mode}）")
        return True
