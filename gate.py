# -*- coding: utf-8 -*-
"""门禁、直接回复与配置体检（CacheFirst 的一部分，由 main.py 混入）。"""

import asyncio
import json
import os
import time
import zipfile
from astrbot.api import logger
from . import paths as P
from . import localemb
from . import backup_crypto
from .core import (
    _err,
    _ALLOC,
    TextPart,
    MessageChain,
    LITE_PLUGINS,
    PANEL_WRITE_ENABLED,
)

class GateMixin:
    async def _apply_cfg(self, key, value) -> bool:
        """把配置写回框架（三种保存方式兼容），失败只计数不抛。"""
        if str(key) in ("provider_id", "task_models"):
            self._llm_good_provider = None
        try:
            saver = getattr(self.cfg, "save_config_async", None)
            if saver is not None:
                await saver({key: value})
                self._check_cache = (0.0, None)   # 配置变了，体检缓存失效
                return True
            saver = getattr(self.cfg, "save_config", None)
            if saver is not None:
                saver({key: value})
                self._check_cache = (0.0, None)
                return True
            self.cfg[key] = value
            self._check_cache = (0.0, None)
            return True
        except Exception as e:
            _err.hit("apply_cfg", e, warn=True)
            return False

    def _bot_ignores(self):
        """其它 bot 的 QQ 号集合：命中就忽略整条消息（防互聊污染记忆）。"""
        return {x.strip() for x in
                str(self.cfg.get("bot_ignore_ids") or "").split(",") if x.strip()}

    def _owner_ids(self):
        return {x.strip() for x in str(self.cfg.get("owner_ids") or "").split(",") if x.strip()}

    def _is_owner(self, event) -> bool:
        return self._sender(event) in self._owner_ids()

    def _cmd_allowed(self, event, name: str) -> bool:
        """指令门禁：off 不检查；其余模式群、私聊都只认 owner_ids（私聊可用 cmd_gate_private 放开）。"""
        try:
            mode = str(self.cfg.get("cmd_gate") or "owner_in_group").strip().lower()
            if mode in ("", "off", "none", "0"):
                return True
            pub = {x.strip() for x in str(self.cfg.get("cmd_gate_public") or "cf_check,cf_version").split(",") if x.strip()}
            if name in pub:
                return True
            gid = self._group_id(event)
            ids = self._owner_ids()
            if not ids:
                # 白名单为空：一律拒绝（含私聊），避免任何好友都能改人格/删记忆
                return False
            if (not gid) and not bool(self.cfg.get("cmd_gate_private", True)):
                return True    # 显式允许所有人私聊使用
            return self._sender(event) in ids
        except Exception as e:
            logger.warning(f"[memgrow] 门禁检查失败：{e!r}")
            return False

    def _reply(self, event, text: str):
        try:
            event.set_result(event.plain_result(text))
            try:
                event.should_call_llm(False)
            except Exception as e:
                _err.hit("_reply", e, warn=True)
                pass
        except Exception as e:
            logger.warning(f"[memgrow] 直接回复失败：{e!r}")

    def _streaming(self):
        """框架是否流式输出：True/False/None（未知）。流式下反模板/随机延迟不可靠。"""
        try:
            ps = (self.context.get_config() or {}).get("provider_settings") or {}
            return ps.get("streaming_response")
        except Exception:
            return None

    def _try_mkdir(self, p):
        try:
            os.makedirs(p, exist_ok=True)
            return True
        except Exception:
            return False

    def _ci_overrides(self):
        try:
            v = json.loads(str(self.cfg.get("chatin_overrides") or "{}"))
            return v if isinstance(v, dict) else {}
        except Exception:
            return {}

    def _lite_conflicts(self):
        """返回同时启用的 lite 插件 [(目录名, 中文名, 冲突条数)]。"""
        out = []
        try:
            stars = self.context.get_all_stars() or []
        except Exception:
            return out
        for sm in stars:
            name = str(getattr(sm, "root_dir_name", "") or getattr(sm, "name", "") or "")
            if name in LITE_PLUGINS and bool(getattr(sm, "activated", True)):
                label, n = LITE_PLUGINS[name]
                out.append((name, label, n))
        return out

    def _command_conflicts(self):
        """扫描所有插件注册的指令名，返回跨插件重名（含自己的）。"""
        cached = getattr(self, "_cmd_conflicts_cache", None)
        if cached is not None:
            return cached
        out = {}
        try:
            from astrbot.core.star.star_handler import star_handlers_registry
            mine = "astrbot_plugin_memgrow"
            for md in star_handlers_registry:
                mod = str(getattr(md, "handler_module_path", "") or "")
                # 用模块路径做唯一身份，避免不同插件的显示名相同/缺失
                for f in getattr(md, "event_filters", None) or []:
                    names = []
                    cmd = getattr(f, "command_name", None)
                    if cmd:
                        names.append(str(cmd))
                    for a in (getattr(f, "alias", None) or []):
                        names.append(str(a))
                    for name in names:
                        out.setdefault(name, set()).add(mod or mine)
            # 只报“与本插件有关”的冲突；其它插件之间的重名不替它们报
            conflicts = {n: sorted(ps) for n, ps in out.items()
                         if len(ps) > 1
                         and any(mine in p for p in ps)}
        except Exception as e:
            _err.hit("cmd_conflicts", e, warn=False)
            conflicts = {}
        self._cmd_conflicts_cache = conflicts
        return conflicts

    def _backup_health(self):
        """最近一份备份是否可读（含 memory.db）；结果缓存 60 秒，体检高频调用不卡。"""
        cached = getattr(self, "_backup_health_cache", None)
        if cached and time.time() - cached[0] < 60:
            return cached[1]
        try:
            bdir = (str(self.cfg.get("backup_path") or "").strip()
                    or os.path.join(P.data, "backups"))
            zips = sorted((f for f in os.listdir(bdir)
                           if f.endswith((".zip", ".enc"))
                           and (f.startswith("memgrow_")
                                or f.startswith("cache_first_"))))
            if not zips:
                out = ("warn", "备份: 记录过备份但目录里没找到 zip 文件", "")
            elif zips[-1].endswith(".enc"):
                p = os.path.join(bdir, zips[-1])
                pwd = str(self.cfg.get("backup_password") or "").strip()
                if pwd and backup_crypto.is_encrypted(p):
                    out = ("ok", "备份: 最近一份为加密备份（.enc），密码已设置")
                else:
                    out = ("warn", "备份: 最近一份已加密但未设置 backup_password，无法恢复",
                           "/cf_set backup_password 密码（须与备份时一致）")
            else:
                with zipfile.ZipFile(os.path.join(bdir, zips[-1])) as z:
                    ok = "memory.db" in z.namelist()
                out = ("ok" if ok else "warn",
                       "备份: 最近一份 " + ("可读（含 memory.db）" if ok
                                              else "缺少 memory.db，可能不完整"),
                       "")
        except Exception:
            out = ("warn", "备份: 最近一份无法打开，可能损坏",
                   "重新 /cf_backup，并检查备份目录是否被同步盘占用")
        self._backup_health_cache = (time.time(), out)
        return out

    async def provider_list_text(self) -> str:
        """列出框架里真实可用的提供商 ID 与模型名（用于填 task_models）。"""
        provs = []
        try:
            pm = getattr(self.context, "provider_manager", None)
            if pm is not None:
                for name in ("get_all_providers", "get_providers"):
                    fn = getattr(pm, name, None)
                    if not callable(fn):
                        continue
                    try:
                        got = fn()
                        if asyncio.iscoroutine(got):
                            got = await got
                        provs = list(got or [])
                    except Exception:
                        provs = []
                    if provs:
                        break
            if not provs:
                fn = getattr(self.context, "get_all_providers", None)
                if callable(fn):
                    got = fn()
                    if asyncio.iscoroutine(got):
                        got = await got
                    provs = list(got or [])
            if not provs:
                # 再兜底：provider_manager.providers 列表属性
                pm = getattr(self.context, "provider_manager", None)
                lst = getattr(pm, "providers", None) if pm is not None else None
                if isinstance(lst, (list, tuple)):
                    provs = list(lst)
        except Exception as e:
            _err.hit("list_providers", e, warn=True)
        if not provs:
            return ("没读到提供商列表（框架版本不支持枚举）；"
                    "请到后台「服务提供商」复制每项的 ID 字段。")
        lines = ["可用提供商（填 task_models / *_provider_id 时用括号前的 ID）:"]
        for p in provs[:20]:
            pid, model = "", ""
            try:
                meta = p.meta() if callable(getattr(p, "meta", None)) else None
                pid = str(getattr(meta, "id", "") or "")
                model = str(getattr(meta, "model", "") or "")
            except Exception:
                pass
            if not pid:
                try:
                    pid = str((getattr(p, "provider_config", None)
                               or {}).get("id") or "")
                except Exception:
                    pid = ""
            if not pid:
                pid = str(getattr(p, "id", "") or "")
            if not model:
                try:
                    model = str(getattr(p, "model", "") or "")
                except Exception:
                    model = ""
            lines.append(f"- {pid or '（无 ID）'}"
                         + (f"（{model}）" if model else ""))
        return "\n".join(lines)

    def _check_basic(self):
        """配置体检（10 秒缓存）：/cf_status、面板刷新高频调用时省全套检查。

        /cf_check 命令与 /cf_set 保存会主动失效缓存，保证用户显式查看时是新鲜的。
        """
        cached = getattr(self, "_check_cache", None)
        if cached and time.time() - cached[0] < 10:
            return cached[1]
        out = self._check_basic_raw()
        self._check_cache = (time.time(), out)
        return out

    def _check_basic_raw(self):
        out = []
        def add(st, msg, fix=""):
            out.append({"level": st, "text": msg, "fix": fix})
        try:
            add("ok" if TextPart is not None else "bad",
                "TextPart: " + ("可用" if TextPart is not None else "不可用 → 所有后缀注入都会静默失效"))
            add("ok" if MessageChain is not None else "warn",
                "MessageChain: " + ("可用" if MessageChain is not None else "不可用 → 提醒/直接回复可能发不出"))
            pid = str(self.cfg.get("provider_id") or "").strip()
            if pid:
                try:
                    exists = self._find_provider(pid) is not None
                    if not exists:
                        try:
                            p0 = self.context.get_provider_by_id(provider_id=pid)
                            exists = p0 is not None and not asyncio.iscoroutine(p0)
                        except Exception:
                            pass
                except Exception:
                    exists = None
                if exists is False:
                    add("bad", f"模型: provider_id={pid} 找不到对应 Provider",
                        "去配置页重选，或清空 provider_id 用当前会话模型")
                elif exists:
                    add("ok", f"模型: 已指定 {pid}")
            if bool(self.cfg.get("diary_enable", True)):
                try:
                    h, m = int(self.cfg.get("diary_hour", 6)), int(self.cfg.get("diary_minute", 0))
                    add("ok" if 0 <= h <= 23 and 0 <= m <= 59 else "bad",
                        f"日记: 总结时刻 {h:02d}:{m:02d}")
                except Exception:
                    add("bad", "日记: 时刻不是数字")
            if bool(self.cfg.get("evo_enable", True)):
                r = int(self.cfg.get("evo_rounds", 40) or 0)
                add("ok" if r > 0 else "bad", f"进化: 每 {r} 轮提取")
            if bool(self.cfg.get("persona_enable", True)):
                t = int(self.cfg.get("persona_threshold", 10) or 0)
                add("ok" if 0 <= t <= 100 else "bad", f"人格: 阈值 {t}%")
            if bool(self.cfg.get("chatin_enable", False)):
                p = int(self.cfg.get("chatin_prob", 20) or 0)
                add("ok" if 0 <= p <= 100 else "bad", f"接话: 概率 {p}%")
                daily = int(self.cfg.get("chatin_daily", 8) or 0)
                if daily == 0:
                    add("warn", "接话: 每日上限 0 = 不限次数（不是关闭）",
                        "/cf_set chatin_daily 5，或 /cf_set chatin_enable off")
                else:
                    add("ok", f"接话: 每日上限 {daily} 次")
                cd = int(self.cfg.get("chatin_cooldown", 15) or 0)
                if cd == 0:
                    add("warn", "接话: 冷却 0 = 无冷却",
                        "/cf_set chatin_cooldown 15")
                if not str(self.cfg.get("chatin_groups") or "").strip():
                    add("warn", "接话: 未填群号，当前不会接话（必须显式填群号）",
                        "/cf_set chatin_groups 群号1,群号2")
                if str(self.cfg.get("chatin_overrides") or "{}").strip() != "{}" \
                        and not isinstance(self._ci_overrides(), dict):
                    add("bad", "接话: chatin_overrides 不是合法 JSON")
            n_facts = (self.store.count_facts(True) if self.store
                       else len(self.facts or []))
            if n_facts > 20000:
                add("warn", f"事实: {n_facts} 条（>2 万），内存约 "
                    f"{n_facts // 1000}MB，建议归档或设上限",
                    "/cf_set evo_max_facts 20000，或 /memory archive 关键词")
            mode = str(self.cfg.get("cmd_gate") or "owner_in_group").lower()
            ids2 = self._owner_ids()
            gate_blocked = mode not in ("", "off", "none", "0") and not ids2
            if gate_blocked:
                add("bad", "门禁/工具: owner_ids 为空 → 非公开指令（含私聊）和 Agent 工具全部不可用",
                    "去 AstrBot 后台 → 插件配置 → 认主 → 填 owner_ids（此时 /cf_set 也被门禁挡住）")
            else:
                add("ok", f"门禁: {mode}｜白名单 {len(ids2)} 人")
            pinned_n = sum(1 for f in (self.facts or []) if f.get("pinned"))
            if pinned_n > 200:
                add("warn", f"显式记忆: {pinned_n} 条已 pin（trim 不会清理，注意别无限增长）",
                    "/memory_unpin 关键词 可解除")
            if bool(self.cfg.get("memory_recall_enable", True)):
                if bool(self.cfg.get("memory_recall_always", False)):
                    add("ok", "记忆召回: 每轮查索引，分数够才注入")
                elif str(self.cfg.get("memory_recall_words") or "").strip():
                    add("ok", "记忆召回: 命中触发词才召回")
                else:
                    add("warn", "记忆召回: 触发词为空且未开「每轮都查」→ 不会召回",
                        "/cf_set memory_recall_always on，或配置 memory_recall_words")
            if self.store:
                st_db = self._db_stats()
                add("ok", f"数据库: {os.path.basename(self.db_path)} "
                          f"{st_db.get('kb', 0)}KB｜事实 {len(self.facts)} 条"
                          f"｜日记节点 {st_db.get('episodes', 0)} 条"
                          f"｜schema v{st_db.get('schema', '?')}")
            else:
                add("warn", "数据库: 未启用，事实只存在内存，重启会丢",
                    "/cf_repair 一键重建并从最近备份恢复（无需终端）")
            if bool(self.cfg.get("memory_embedding_enable", False)):
                prov = self._emb_provider()
                local_on = bool(self.cfg.get("memory_embed_local_enable", False))
                local_ready = local_on and bool(localemb.engine_kind())
                if prov is not None:
                    add("ok", "语义召回: 使用 "
                        + (self._provider_ident(prov) or "默认"))
                elif local_ready:
                    # 本地引擎生效：用 meta 判定，不触发模型加载
                    meta = localemb.model_meta() or "local"
                    add("ok", f"语义召回: 使用本地引擎（{meta}）")
                elif local_on and localemb.is_android_proot() \
                        and not bool(self.cfg.get("memory_embed_local_force", False)):
                    add("warn", "本地嵌入: 当前环境疑似 Android/proot，"
                        "onnxruntime 已知不稳定，已自动禁用",
                        "本地嵌入入口已隐藏；请配置外部 Embedding Provider")
                else:
                    # 自助修复：把可用的 Provider / 本地引擎直接写成一步指令
                    fix = ""
                    try:
                        cands = []
                        provs = (self.context.get_all_embedding_providers()
                                 if self.context else [])
                        for ep in provs[:3]:
                            pid = self._provider_ident(ep)
                            if pid and pid not in cands:
                                cands.append(pid)
                        if cands:
                            fix = "/cf_set memory_embedding_provider " + cands[0]
                            if len(cands) > 1:
                                fix += "（可选：" + " / ".join(cands) + "）"
                    except Exception:
                        pass
                    if not fix:
                        fix = ("本地嵌入入口已隐藏；请配置外部 Embedding Provider，"
                               "或 /cf_set memory_embedding_enable off")
                    add("warn", "语义召回: 已开启但没找到 Embedding Provider，"
                        "将退回字面召回", fix)
            if bool(self.cfg.get("mood_care_material_enable", False)) \
                    and not bool(self.cfg.get("mood_enable", False)):
                add("warn", "关心素材: 已开启但情绪判读未开，素材永远不会触发",
                    "/cf_set mood_enable on，或 /cf_set mood_care_material_enable off")
            try:
                _raw_tm = str(self.cfg.get("task_models") or "").strip()
                _tm = {}
                if _raw_tm:
                    _data = json.loads(_raw_tm)
                    if isinstance(_data, dict):
                        _tm = {str(k): str(v) for k, v in _data.items() if v}
                for _task, _pid in list(_tm.items())[:8]:
                    _ok, _model = False, ""
                    try:
                        _p = self._find_provider(_pid)
                        _ok = _p is not None
                        if _ok:
                            for _getter in ("get_model", "model"):
                                try:
                                    _v = (getattr(_p, _getter)() if callable(
                                        getattr(_p, _getter, None))
                                        else getattr(_p, _getter, ""))
                                    if _v:
                                        _model = str(_v)
                                        break
                                except Exception:
                                    continue
                            if not _model:
                                try:
                                    _model = str(getattr(_p.meta(), "model", "") or "")
                                except Exception:
                                    _model = ""
                    except Exception:
                        _ok = False
                    add("ok" if _ok else "warn",
                        f"任务模型: {_task} → {_pid}"
                        + (f"（{_model}）" if _ok and _model else "")
                        + ("" if _ok else "（找不到，将回退会话模型）"),
                        "" if _ok else "/cf_set task_models 里换成提供商列表的 ID")
            except Exception:
                add("warn", "任务模型: task_models 不是合法 JSON，已忽略",
                    '例：/cf_set task_models {"mood":"你的提供商ID"}')

            # 兼容旧式"每任务 Provider ID"字段（task_models 优先，重复的不再报）
            _legacy_tasks = [
                ("mood_provider_id", "mood"),
                ("persona_judge_provider_id", "persona_judge"),
                ("persona_style_judge_provider", "style_judge"),
                ("entity_llm_provider", "entity_extract"),
                ("chatin_relevance_judge_provider", "relevance_judge"),
            ]
            for _key, _task in _legacy_tasks:
                try:
                    if _task in _tm:
                        continue
                    _pid = str(self.cfg.get(_key) or "").strip()
                    if not _pid:
                        continue
                    _p = self._find_provider(_pid)
                    _ok = _p is not None
                    _model = ""
                    if _ok:
                        for _getter in ("get_model", "model"):
                            try:
                                _v = (getattr(_p, _getter)() if callable(
                                    getattr(_p, _getter, None))
                                    else getattr(_p, _getter, ""))
                                if _v:
                                    _model = str(_v)
                                    break
                            except Exception:
                                continue
                        if not _model:
                            try:
                                _model = str(getattr(_p.meta(), "model", "") or "")
                            except Exception:
                                _model = ""
                    add("ok" if _ok else "warn",
                        f"任务模型: {_task} → {_pid}"
                        + (f"（{_model}）" if _ok and _model else "")
                        + ("" if _ok else "（找不到，将回退会话模型）"),
                        "" if _ok else f"/cf_set {_key} 改成提供商列表里的 ID")
                except Exception:
                    continue
            if bool(self.cfg.get("memory_embed_local_force", False)) \
                    and not bool(self.cfg.get("memory_embed_local_enable", False)):
                add("warn", "本地嵌入: 只开了强制开关，入口已隐藏，不会生效",
                    "请改用外部 Embedding Provider")
            _ded = str(self.cfg.get("diary_export_dir") or "").strip()
            if _ded:
                if os.path.isdir(_ded):
                    add("ok" if os.access(_ded, os.W_OK) else "warn",
                        f"日记镜像目录: {_ded}",
                        "" if os.access(_ded, os.W_OK) else "目录不可写，请换路径或授权")
                else:
                    add("ok", f"日记镜像目录: {_ded}（首次导出时创建）")
            if bool(self.cfg.get("advanced_mode", False)):
                add("ok", "配置: 高级项已展开（advanced_mode=on）")
            stale = getattr(self, "_stale_cfg", None) or []
            if stale:
                add("warn", f"配置: 有 {len(stale)} 个旧键已忽略（{', '.join(stale[:5])}）",
                    "去后台插件配置页点一次保存即可清理，或忽略（不影响使用）")
            if getattr(self, "_localemb_fused", False):
                add("warn", "本地嵌入: 上次运行中崩溃，已自动停用（入口已隐藏）",
                    "请改用外部 Embedding Provider")
            if self.backup_last:
                age = (time.time() - self.backup_last) / 3600
                add("ok" if age < 48 else "warn", f"备份: 上次 {age:.0f} 小时前")
            else:
                add("warn", "备份: 还没有执行过", "/cf_backup")
            if self.store:
                try:
                    pend = self._db_stats().get("pending", 0)
                    if pend:
                        add("ok", f"记忆整理: {pend} 条待审（/memory_review）")
                except Exception as e:
                    _err.hit("add", e, warn=True)
                    pass
            if str(self.cfg.get("inject_alloc") or "legacy").lower() == "percent":
                add("ok" if _ALLOC is not None else "bad",
                    "注入分配: percent" + ("" if _ALLOC is not None
                                         else "（alloc.py 缺失，已回退 legacy）"))
            fl = sum(int(v or 0) for v in (self._inj_fail or {}).values())
            if fl:
                detail = "、".join(f"{k} {v}" for k, v in (self._inj_fail or {}).items())
                add("warn", f"注入失败: {fl} 次（{detail}）", "看日志；持续出现请反馈")
            sk = sum(int(v or 0) for v in (self._alloc_skip or {}).values())
            if sk:
                add("warn", f"预算跳过: 今日 {sk} 次（/cf_status 看明细）",
                    "/cf_set inject_alloc percent")
            conflicts = self._command_conflicts()
            if conflicts:
                detail = "、".join(f"/{n}" for n in sorted(conflicts)[:4])
                add("warn", f"指令冲突: 有 {len(conflicts)} 个跨插件重名（{detail}）",
                    "重名可能双触发；可停用冲突插件，或让作者改用 cf_ 前缀")
            lites = self._lite_conflicts()
            if lites:
                total = sum(n for _name, _label, n in lites)
                detail = "、".join(f"{label}({n})" for _name, label, n in lites)
                add("warn", f"共存: 检测到 {len(lites)} 个 lite 插件（{detail}），共 {total} 条同名指令",
                    "停用 lite 插件；本插件对应模块已覆盖这些功能（见《功能说明与影响》）")
            add("ok", "唤醒: 群 @ 兜底已启用（框架未判定唤醒时强制回复）")
            if bool(self.cfg.get("notify_enable", False)) \
                    and not str(getattr(self, "_owner_umo", "") or ""):
                add("warn", "通知: 已开启但还没识别到主人会话，通知/告警无法送达",
                    "主人私聊机器人任意一句话即可完成识别")
            if bool(self.cfg.get("tools_enable", True)):
                if bool(self.cfg.get("tools_owner_only", True)) and not self._owner_ids():
                    if not gate_blocked:
                        add("warn", "工具: 仅主人可用，但 owner_ids 为空 → 工具实际上谁都调不了",
                            "/cf_set owner_ids 你的QQ号")
                else:
                    add("ok", "工具: 已注册 cf_tool_memory_search / cf_tool_diary_search / cf_tool_fact_add / cf_tool_memory_forget / cf_tool_memory_related / cf_tool_memory_rel"
                              + ("（仅主人）" if bool(self.cfg.get("tools_owner_only", True))
                                 else "（所有人）"))
            else:
                add("warn", "工具: 已关闭，模型无法主动检索记忆")
            if bool(self.cfg.get("antitemplate_enable", False)):
                stream = self._streaming()
                if stream is True:
                    add("warn", "反模板: 已开启；框架流式输出下可能不生效",
                        "/cf_set antitemplate_enable off，或在框架配置里关闭流式输出")
                elif stream is False:
                    add("ok", "反模板: 已开启（框架非流式，正常生效）")
                else:
                    add("warn", "反模板: 已开启；流式输出下可能不生效（框架配置未知）")
            if bool(self.cfg.get("reply_delay_enable", True)) and self._streaming() is True:
                add("warn", "随机延迟: 已开启但框架为流式输出，延迟不会生效",
                    "/cf_set reply_delay_enable off")
            if bool(self.cfg.get("diary_handoff_enable", False)) \
                    and not bool(self.cfg.get("diary_enable", True)):
                add("warn", "交接日记: 已开启但日记模块关闭，不会生成交接笔记",
                    "/cf_set diary_enable on，或 /cf_set diary_handoff_enable off")
            if bool(self.cfg.get("chatin_relevance_enable", False)) \
                    and not bool(self.cfg.get("chatin_enable", False)):
                add("warn", "相关度闸门: 已开启但接话整体关闭，不会生效",
                    "/cf_set chatin_enable on，或 /cf_set chatin_relevance_enable off")
            if bool(self.cfg.get("chatin_relevance_enable", False)) \
                    and str(self.cfg.get("chatin_keywords") or "").strip():
                add("warn", "相关度闸门: chatin_keywords 是硬过滤且先于闸门生效，"
                            "不含关键词的话题消息到不了闸门；想靠话题重合放行请清空关键词",
                    "/cf_set chatin_keywords （留空）")
            if PANEL_WRITE_ENABLED and bool(
                    self.cfg.get("webui_write_enable", False)):
                admins = str(self.cfg.get("webui_admin_users") or "").strip()
                add("ok" if admins else "warn",
                    "面板直连写: 已开启（"
                    + ("白名单 " + admins if admins else "未设白名单，登录面板的账号都可写")
                    + "）",
                    "" if admins else "/cf_set webui_admin_users 面板用户名")
            # ---- v2.3.6 配置互检 ----
            ignores = self._bot_ignores()
            owner_in_ignore = ignores & self._owner_ids()
            if owner_in_ignore:
                add("bad", "bot_ignore_ids 里包含主人号（会不回复主人）："
                    + ",".join(sorted(owner_in_ignore)),
                    "/cf_bot_ignore del " + " ".join(sorted(owner_in_ignore)))
            if str(self.cfg.get("inject_alloc") or "legacy").lower() == "percent" \
                    and int(self.cfg.get("inject_budget_chars", 2000) or 0) < 400:
                add("warn", "注入分配: percent 但预算 <400 字，记忆/判读可能全被挤掉",
                    "/cf_set inject_budget_chars 800")
            if bool(self.cfg.get("chatin_enable", False)) \
                    and not bool(self.cfg.get("chatin_score_enable", True)) \
                    and int(self.cfg.get("chatin_prob", 20) or 0) <= 0:
                add("warn", "接话: 已开启但评分关闭且概率为 0，永远不会接",
                    "/cf_set chatin_prob 20，或 /cf_set chatin_score_enable on")
            if bool(self.cfg.get("diary_handoff_enable", False)) \
                    and int(self.cfg.get("diary_handoff_min_rounds", 30) or 0) == 0:
                add("warn", "交接日记: 最小轮数为 0 = 永不生成",
                    "/cf_set diary_handoff_min_rounds 30")
            if bool(self.cfg.get("memory_time_range_enable", False)) \
                    and not bool(self.cfg.get("memory_recall_enable", True)):
                add("warn", "时间范围召回: 已开启但记忆召回整体关闭，不会生效",
                    "/cf_set memory_recall_enable on")
            if str(self.cfg.get("prompts_override") or "").strip():
                try:
                    po = json.loads(str(self.cfg.get("prompts_override") or "{}"))
                    if not isinstance(po, dict):
                        add("bad", "prompts_override 不是 JSON 对象（{...}）",
                            "/cf_set prompts_override {}")
                except Exception:
                    add("bad", "prompts_override 不是合法 JSON",
                        "/cf_set prompts_override {}")
            # 备份健康：最近一份 zip 能否打开且含 memory.db（结果缓存 60 秒）
            if self.backup_last and not str(
                    self.cfg.get("backup_password") or "").strip():
                add("warn", "备份: 当前未加密（含明文记忆库），建议设置 backup_password",
                    "/cf_set backup_password 你的密码（设置后新备份为 .enc）")
            if self.backup_last:
                level, text, fix = self._backup_health()
                add(level, text, fix)
            if bool(self.cfg.get("remind_enable", True)):
                pending = len([r for r in self.reminders if not r.get("done")])
                add("ok", f"提醒: {pending} 条待触发")
            if bool(self.cfg.get("backup_enable", True)):
                p = str(self.cfg.get("backup_path") or "").strip()
                if p:
                    add("ok" if (os.path.isdir(p) or self._try_mkdir(p)) else "bad",
                        f"备份: 目录 {p}")
                else:
                    add("ok", f"备份: 使用 {os.path.join(P.data, 'backups')}")
            err_rows = [r for r in _err.summary(6) if r["level"] in ("critical", "warn")]
            if err_rows:
                crit = [r for r in err_rows if r["level"] == "critical"]
                warn = [r for r in err_rows if r["level"] == "warn"]
                text = f"运行期错误: 严重 {len(crit)} 类｜警告 {len(warn)} 类"
                detail = "、".join(f"{r['key']}×{r['n']}" for r in (crit + warn)[:4])
                fix = ""
                if any(r["key"].startswith(("store", "restore", "repair")) for r in crit):
                    fix = "/cf_repair 重建库并从备份恢复"
                elif crit:
                    fix = "/cf_status 看明细；紧急时 /cf_repair"
                add("bad" if crit else "warn", text + f"（{detail}）", fix)
            try:
                probe = os.path.join(P.data, ".wtest")
                with open(probe, "w") as f:
                    f.write("ok")
                os.remove(probe)
                add("ok", f"数据目录可写: {P.data}")
            except Exception:
                add("bad", f"数据目录不可写: {P.data}")
        except Exception as e:
            add("bad", f"自检异常: {e!r}")
        return out
