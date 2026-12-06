# -*- coding: utf-8 -*-
"""时间/事件辅助、LLM 调用与注入分配（CacheFirst 的一部分，由 main.py 混入）。"""

import asyncio
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from .base import logger
from . import paths as P
from .base import (
    LLMError,
    _err,
    _ALLOC,
)

class LlmMixin:
    @staticmethod
    def _discard_coro(p):
        """如果是协程就关闭它（同步上下文拿不到结果，别让它冒充提供商对象）。"""
        try:
            if asyncio.iscoroutine(p):
                p.close()
                return True
        except Exception:
            pass
        return False

    def _find_provider(self, pid: str):
        """按 ID 找提供商（同步版；异步 API 返回的协程会关闭并跳过）。"""
        pid = str(pid or "").strip()
        if not pid:
            return None
        ctx = self.context
        for attr in ("get_provider_by_id", "get_provider"):
            fn = getattr(ctx, attr, None)
            if not callable(fn):
                continue
            for call in (lambda _f=fn: _f(provider_id=pid),
                         lambda _f=fn: _f(pid),
                         lambda _f=fn: _f(id=pid)):
                try:
                    p = call()
                    if self._discard_coro(p):
                        continue
                    if p is not None:
                        return p
                except TypeError:
                    continue
                except Exception:
                    continue
        pm = getattr(ctx, "provider_manager", None)
        for attr in ("get_provider_by_id", "get_provider"):
            fn = getattr(pm, attr, None) if pm is not None else None
            if callable(fn):
                try:
                    p = fn(pid)
                    if p is not None:
                        return p
                except Exception:
                    continue
        return None

    async def _find_provider_async(self, pid: str):
        """按 ID 找提供商（异步版：框架 API 是协程时直接 await）。"""
        pid = str(pid or "").strip()
        if not pid:
            return None
        ctx = self.context
        for attr in ("get_provider_by_id", "get_provider"):
            fn = getattr(ctx, attr, None)
            if not callable(fn):
                continue
            for call in (lambda _f=fn: _f(provider_id=pid),
                         lambda _f=fn: _f(pid),
                         lambda _f=fn: _f(id=pid)):
                try:
                    p = call()
                    if asyncio.iscoroutine(p):
                        p = await p
                    if p is not None:
                        return p
                except TypeError:
                    continue
                except Exception:
                    continue
        return None

    async def _task_provider(self, task: str, umo: str = None):
        """任务→模型路由：task_models > 各任务自己的 provider 配置 > 当前会话模型。"""
        try:
            pid = self._task_models().get(task) or ""
            if not pid:
                # 各任务自带的 provider 配置（兼容旧配置，静态检查要求字面引用）
                if task == "mood":
                    pid = str(self.cfg.get("mood_provider_id") or "").strip()
                elif task == "persona_judge":
                    pid = str(self.cfg.get("persona_judge_provider_id") or "").strip()
                elif task == "style_judge":
                    pid = str(self.cfg.get("persona_style_judge_provider") or "").strip()
                elif task == "entity_extract":
                    pid = str(self.cfg.get("entity_llm_provider") or "").strip()
                elif task == "relevance_judge":
                    pid = str(self.cfg.get("chatin_relevance_judge_provider") or "").strip()
            if pid:
                p = await self._find_provider_async(pid)
                if p is not None:
                    return p
                logger.warning(f"[memgrow] 任务「{task}」的模型 {pid} 找不到，回退会话模型")
        except Exception as e:
            _err.hit("task_provider", e, warn=False)
        return await self._provider(umo)

    def _task_models(self):
        """task_models 配置（JSON 对象）解析缓存：{任务名: provider_id}。"""
        raw = str(self.cfg.get("task_models") or "").strip()
        cached = getattr(self, "_task_models_cache", None)
        if cached and cached[0] == raw:
            return cached[1]
        out = {}
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    out = {str(k): str(v) for k, v in data.items() if v}
            except Exception:
                logger.warning("[memgrow] task_models 不是合法 JSON，已忽略")
        self._task_models_cache = (raw, out)
        return out

    def _prompt_overrides(self):
        """prompts_override 配置（JSON 对象）解析缓存：{提示词名: 覆盖文本}。"""
        raw = str(self.cfg.get("prompts_override") or "").strip()
        cached = getattr(self, "_prompts_cache", None)
        if cached and cached[0] == raw:
            return cached[1]
        out = {}
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    out = {str(k): str(v) for k, v in data.items() if v}
            except Exception:
                logger.warning("[memgrow] prompts_override 不是合法 JSON，已忽略")
        self._prompts_cache = (raw, out)
        return out

    def _prompt(self, name: str, default: str) -> str:
        """提示词外置：prompts_override 里同名键覆盖内置提示词，便于调风格/换语言。"""
        try:
            return self._prompt_overrides().get(name, default)
        except Exception:
            return default

    def _strings_overrides(self):
        """strings_override 配置（JSON 对象）解析缓存：{回复文案键: 覆盖文本}。"""
        raw = str(self.cfg.get("strings_override") or "").strip()
        cached = getattr(self, "_strings_cache", None)
        if cached and cached[0] == raw:
            return cached[1]
        out = {}
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    out = {str(k): str(v) for k, v in data.items() if v}
            except Exception:
                logger.warning("[memgrow] strings_override 不是合法 JSON，已忽略")
        self._strings_cache = (raw, out)
        return out

    def _lang_en(self):
        """内置英文语言包（i18n/en.json），缓存读取。"""
        cached = getattr(self, "_lang_en_cache", None)
        if cached is not None:
            return cached
        out = {}
        try:
            p = os.path.join(P.BASE, "i18n", "en.json")
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        out = {str(k): str(v) for k, v in data.items() if v}
        except Exception:
            pass
        self._lang_en_cache = out
        return out

    def _t(self, key: str, default: str) -> str:
        """回复文案三级回退：strings_override > 语言包（lang=en）> 内置中文。"""
        try:
            ov = self._strings_overrides().get(key)
            if ov:
                return str(ov)
            if str(self.cfg.get("lang") or "zh").strip().lower() == "en":
                en = self._lang_en().get(key)
                if en:
                    return str(en)
            return default
        except Exception:
            return default

    def _tz(self):
        try:
            return timezone(timedelta(hours=float(self.cfg.get("tz_offset_hours", 8.0))))
        except Exception:
            return timezone(timedelta(hours=8.0))

    def _now(self) -> datetime:
        try:
            off = float(self.cfg.get("tz_offset_hours", 8.0))
        except Exception:
            off = 8.0
        return datetime.now(timezone(timedelta(hours=off)))

    def _day(self, dt: datetime = None) -> str:
        return (dt or self._now()).strftime("%Y-%m-%d")

    def _group_id(self, event) -> str:
        try:
            v = event.get_group_id()
            return str(v) if v else ""
        except Exception:
            try:
                v = getattr(event.message_obj, "group_id", "")
                return str(v) if v else ""
            except Exception:
                return ""

    def _sender(self, event) -> str:
        try:
            return str(event.get_sender_id() or "")
        except Exception:
            return ""

    def _sender_name(self, event) -> str:
        try:
            return str(event.get_sender_name() or "")
        except Exception:
            return ""

    def _woken(self, event) -> bool:
        """是否被 @ / 唤醒词 / 私聊真正唤醒。

        不能用 is_wake_up()：框架对任何匹配到 handler 的监听器都会把
        event.is_wake 置 True（waking_check/stage.py），监听器内部恒为真。
        """
        try:
            return bool(getattr(event, "is_at_or_wake_command", False))
        except Exception:
            return False

    def _is_self(self, event) -> bool:
        try:
            sid = str(getattr(event.message_obj, "self_id", "") or "")
            return bool(sid and sid == self._sender(event))
        except Exception:
            return False

    def _msg_text(self, event) -> str:
        try:
            return (getattr(event.message_obj, "message_str", "") or "").strip()
        except Exception:
            return ""

    def _is_plugin_llm_request(self, event, req=None) -> bool:
        """是否是其它插件经 Agent 链路的 ProviderRequest（主对话没有这个 extra）。"""
        try:
            pr = event.get_extra("provider_request")
        except Exception:
            return False
        # 传 req 时比对身份：避免插件请求的 extra 残留到同一事件的自然主请求
        return pr is not None and (req is None or pr is req)

    def _looks_like_main_llm(self, event) -> bool:
        """主对话的保守判定：有文本且被唤醒。

        4.29/4.30 也会给主请求塞 provider_request，单靠 extra 会误杀主对话；
        这里宁可漏隔离，也不让记忆注入被旧配置静默挡掉。
        """
        try:
            return bool(self._msg_text(event)) and bool(
                getattr(event, "is_at_or_wake_command", False))
        except Exception:
            return False

    def _cfg_f(self, key: str, default: float) -> float:
        """读数值配置：缺省/空/非法回退 default；显式 0 保留（0 不等于未配置）。"""
        try:
            v = self.cfg.get(key, default)
        except Exception:
            return float(default)
        if v is None or (isinstance(v, str) and not v.strip()):
            return float(default)
        try:
            return float(v)
        except (TypeError, ValueError):
            return float(default)

    def _strip_at_prefix(self, event) -> None:
        """剥掉消息开头的 @ 段，让「@机器人 /命令」也能命中命令。

        只改 message_obj.message_str，不动消息链里的 At 组件，
        这样唤醒判断（is_wake_up / is_at_or_wake_command）不受影响。
        """
        if not bool(self.cfg.get("cmd_strip_at", True)):
            return
        try:
            mo = getattr(event, "message_obj", None)
            raw = (getattr(event, "message_str", "") or "").strip()
            if not raw and mo is not None:
                raw = (getattr(mo, "message_str", "") or "").strip()
            if not raw:
                return
            m = re.match(r"^\s*(?:\[At:[^\]]+\]\s*|@[^\s/]+[\s]*)+", raw)
            if not m:
                return
            rest = raw[m.end():].strip()
            if not rest.startswith("/"):
                return
            try:
                event.message_str = rest
            except Exception as e:
                _err.hit("_strip_at_prefix", e, warn=False)
                pass
            if mo is not None:
                try:
                    mo.message_str = rest
                except Exception as e:
                    _err.hit("_strip_at_prefix", e, warn=False)
                    pass
            logger.debug(f"[memgrow] 剥离命令前 @：{raw[:30]!r} -> {rest[:30]!r}")
        except Exception as e:
            logger.warning(f"[memgrow] 剥离 @ 失败：{e!r}")

    def _cached_good_provider(self):
        """上次连接失败后成功使用的备用 provider，30 分钟内优先复用。"""
        item = getattr(self, "_llm_good_provider", None)
        if not item:
            return None
        prov, ts = item[0], item[1]
        if time.time() - ts > 1800:
            self._llm_good_provider = None
            return None
        return prov

    def _remember_good_provider(self, prov):
        if prov is None:
            return
        self._llm_good_provider = (prov, time.time())

    async def _provider(self, umo: str = None):
        pid = str(self.cfg.get("provider_id") or "").strip()
        if not pid:
            good = self._cached_good_provider()
            if good is not None:
                logger.info("[memgrow] 优先复用上次成功的备用 provider")
                return good
        try:
            if pid:
                p = await self._find_provider_async(pid)
                if p is not None:
                    return p
                _err.hit("provider_id_missing", None, warn=True)
                logger.warning(f"[memgrow] provider_id={pid} 找不到，回退会话模型")
            if umo:
                # 会话级 provider 可能没配；回退默认 provider，否则日记/进化会静默为空
                p = await self.context.get_using_provider_async(umo=umo)
                if p is not None:
                    return p
                logger.debug("[memgrow] 会话 provider 为空，回退默认 provider")
            return await self.context.get_using_provider_async()
        except Exception as e:
            _err.hit("get_provider", e, warn=True)
            return None

    async def _all_providers(self):
        try:
            pm = getattr(self.context, "provider_manager", None)
            if pm is not None:
                for name in ("get_all_providers", "get_providers"):
                    fn = getattr(pm, name, None)
                    if not callable(fn):
                        continue
                    got = fn()
                    if asyncio.iscoroutine(got):
                        got = await got
                    if got:
                        return list(got)
            fn = getattr(self.context, "get_all_providers", None)
            if callable(fn):
                got = fn()
                if asyncio.iscoroutine(got):
                    got = await got
                if got:
                    return list(got)
        except Exception as e:
            _err.hit("all_providers", e, warn=False)
        return []

    @staticmethod
    def _conn_error(e) -> bool:
        s = (type(e).__name__ + " " + str(e)).lower()
        return any(x in s for x in
                   ("apiconnection", "connection", "connecterror",
                    "timed out", "timeout"))

    def _llm_semaphore(self):
        try:
            loop = asyncio.get_running_loop()
        except Exception:
            return None
        sem = self._llm_sems.get(id(loop))
        if sem is None:
            n = max(1, min(10, int(self.cfg.get("llm_max_concurrency", 3) or 3)))
            sem = asyncio.Semaphore(n)
            if len(self._llm_sems) > 8:
                self._llm_sems.clear()
            self._llm_sems[id(loop)] = sem
        return sem

    async def _llm(self, purpose: str, prompt: str, system: str = "",
                   timeout: float = 30.0, provider=None, attempts: int = 1) -> str:
        """统一模型调用：超时、日志、按用途统计；失败抛 LLMError。"""
        prov = provider
        if prov is None:
            # task_models 里配了该用途就按用途路由（memory_review/profile 等
            # 没有显式传 provider 的调用也能走便宜模型）
            _pid = self._task_models().get(purpose) or ""
            if _pid:
                prov = await self._find_provider_async(_pid)
                if prov is None:
                    logger.warning(
                        f"[memgrow] 任务「{purpose}」的模型 {_pid} 找不到，回退会话模型")
            if prov is None:
                prov = await self._provider()
        if prov is None:
            raise LLMError("no provider")
        candidates = [prov]
        last = None
        ci = 0
        while ci < len(candidates):
            prov = candidates[ci]
            need_fallback = False
            for i in range(max(1, int(attempts or 1))):
                t0 = time.time()
                try:
                    sem = self._llm_semaphore()
                    if sem is None:
                        resp = await asyncio.wait_for(
                            prov.text_chat(prompt=prompt, contexts=[],
                                           system_prompt=system or None),
                            timeout=float(timeout or 30))
                    else:
                        async with sem:
                            resp = await asyncio.wait_for(
                                prov.text_chat(prompt=prompt, contexts=[],
                                               system_prompt=system or None),
                                timeout=float(timeout or 30))
                    dt = time.time() - t0
                    self._llm_lat["n"] += 1
                    self._llm_lat["sum"] += dt
                    self._llm_lat["last"] = dt
                    self._llm_lat["max"] = max(self._llm_lat["max"], dt)
                    text = (getattr(resp, "completion_text", "") or "").strip()
                    if not text:
                        self._llm_errors["empty"] += 1
                    self._stat_llm(purpose, len(prompt) + len(system), len(text))
                    u = getattr(resp, "usage", None)
                    if u is not None:
                        cached = int(getattr(u, "input_cached", 0) or 0)
                        other = int(getattr(u, "input_other", 0) or 0)
                        self._stat_cache(cached, cached + other, purpose)
                    if ci > 0 or prov is not candidates[0]:
                        self._remember_good_provider(prov)
                    elif getattr(self, "_llm_good_provider", None):
                        # 缓存的备用 provider 这次作为首选成功，续期
                        self._remember_good_provider(prov)
                    return text
                except asyncio.TimeoutError as e:
                    self._llm_errors["timeout"] += 1
                    last = e
                    # 超时不重试同一 provider；若有备用 provider 可以换一条链路
                    need_fallback = True
                    break
                except Exception as e:
                    if "429" in str(e) or "rate" in str(e).lower():
                        self._llm_errors["rate"] += 1
                    last = e
                    need_fallback = self._conn_error(e)
                    if need_fallback:
                        break
                if i + 1 < max(1, int(attempts or 1)):
                    await asyncio.sleep(0.5)
            if need_fallback and ci == 0:
                try:
                    for p in await self._all_providers():
                        if p is prov or id(p) == id(prov):
                            continue
                        pid1, pid2 = self._provider_ident(p), self._provider_ident(prov)
                        if pid1 and pid2 and pid1 == pid2:
                            continue
                        candidates.append(p)
                        if len(candidates) >= 3:
                            break
                    if len(candidates) > 1:
                        logger.warning(
                            f"[memgrow] {purpose} 连接失败，切换备用 provider 重试")
                except Exception:
                    pass
            ci += 1
        logger.warning(f"[memgrow] {purpose} 调用失败：{last!r}")
        raise LLMError(f"{purpose}: {last!r}")

    def _inject(self, req, key: str, text: str, stat: bool = False) -> bool:
        """统一的尾部临时注入：TextPart 包装、临时标记、统计、失败计数都在这。"""
        if not text:
            return False
        try:
            make_part = getattr(self, "_host_text_part", None)
            if make_part is None:
                return False
            part = make_part(text)
            if part is None:
                return False
            req.extra_user_content_parts.append(part)
        except Exception as e:
            self._inj_fail[key] = int(self._inj_fail.get(key, 0) or 0) + 1
            logger.warning(f"[memgrow] 注入 {key} 失败：{e!r}")
            return False
        if stat:
            self._stat(key, len(text))
        return True

    def _alloc_weights(self):
        default = {"memory": 60, "mood": 40}
        raw = str(self.cfg.get("inject_weights") or "").strip()
        cached = getattr(self, "_w_cache", None)
        if cached and cached[0] == raw:
            return cached[1]
        if not raw:
            self._w_cache = (raw, default)
            return default
        try:
            data = json.loads(raw)
        except Exception:
            logger.warning("[memgrow] inject_weights 不是合法 JSON，用默认权重")
            return default
        out = dict(default)
        for k, v in (data or {}).items():
            try:
                out[str(k)] = max(0.0, float(v))
            except Exception as e:
                _err.hit("_alloc_weights", e, warn=False)
                continue
        self._w_cache = (raw, out)
        return out

    def _alloc_tick(self):
        today = self._day()
        if self._alloc_day != today:
            self._alloc_day = today
            self._alloc_used = {}
            self._alloc_alloc = {}
            self._alloc_skip = {}
            self._alloc_cut = {}

    def _note_memory_shown(self, block: str, umo: str = ""):
        try:
            ws = set()
            for line in block.splitlines():
                line = line.strip()
                if line.startswith("- "):
                    body = re.sub(r"^- \[[^\]]*\]\s*", "", line)
                    body = re.sub(r"^- ", "", body)
                    ws |= self._bigrams(body)
            if len(self._pending_recalls) > 100:
                self._pending_recalls.clear()
            self._pending_recalls[umo or ""] = {
                "words": ws, "ts": time.time(),
                "facts": list(getattr(self, "_last_recall_facts", []))}
            self._recall_stats["shown"] = int(self._recall_stats.get("shown", 0)) + 1
        except Exception as e:
            logger.warning(f"[memgrow] 记忆统计失败：{e!r}")

    def _finish_alloc(self, req, collected, budget: int, base_chars: int):
        """percent 模式：把收集到的弹性块按预算分配后追加。"""
        self._alloc_tick()
        used = sum(len(getattr(p, "text", "") or "")
                   for p in getattr(req, "extra_user_content_parts", []) or [])
        pool = max(0, int(budget) - max(0, used - int(base_chars)))
        weights = self._alloc_weights()
        items = []
        for c in collected:
            c = dict(c)
            c["weight"] = weights.get(c["key"], c.get("weight", 10))
            items.append(c)
        try:
            finals, info = _ALLOC.plan_budget(pool, items)
        except Exception as e:
            logger.warning(f"[memgrow] 预算分配失败，回退直接注入：{e!r}")
            for c in collected:
                self._inject(req, c["key"], c["text"], stat=True)
            return
        for c in collected:
            key = c["key"]
            text = finals.get(key)
            if not text:
                self._alloc_skip[key] = int(self._alloc_skip.get(key, 0)) + 1
                continue
            if self._inject(req, key, text, stat=True):
                st = info.get(key) or {}
                self._alloc_used[key] = int(self._alloc_used.get(key, 0)) + len(text)
                self._alloc_alloc[key] = int(self._alloc_alloc.get(key, 0)) + int(st.get("alloc", 0))
                if st.get("cut"):
                    self._alloc_cut[key] = int(self._alloc_cut.get(key, 0)) + 1
                if key == "memory":
                    self._note_memory_shown(text, c.get("umo", ""))
        logger.debug(f"[memgrow] 预算池 {pool}｜" + "｜".join(
            f"{c['key']} {len(finals.get(c['key'], ''))}" for c in collected))

    def _stat(self, mod: str, n: int):
        if not bool(self.cfg.get("inject_stats_enable", True)):
            return
        today = self._day()
        if self._stat_day != today:
            if self._stat_day:
                # 跨天翻页：把昨天的注入量/召回采纳压进 7 日趋势
                try:
                    rs = self._recall_stats or {}
                    self._stat_hist.append({
                        "day": self._stat_day,
                        "chars": sum(int(v or 0) for v in (self._stats or {}).values()),
                        "shown": int(rs.get("shown") or 0),
                        "adopted": int(rs.get("adopted") or 0),
                    })
                    self._stat_hist = self._stat_hist[-7:]
                except Exception:
                    pass
            self._stat_day = today
            self._stats = {}
        self._stats[mod] = int(self._stats.get(mod, 0)) + int(n)
