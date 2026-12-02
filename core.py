# -*- coding: utf-8 -*-
"""共享常量与工具函数：被 main.py 与各 mixin 模块 import。"""
import importlib.util as _ilu
import os
import re
import time

from astrbot.api import logger
from astrbot.api.event import filter

try:
    from astrbot.api.star import StarTools
except Exception:
    StarTools = None

try:
    from astrbot.core.agent.message import TextPart
except Exception:
    TextPart = None

try:
    import astrbot.api.message_components as Comp
except Exception:
    Comp = None

try:
    from astrbot.api.event import MessageChain
except Exception:
    MessageChain = None

from . import paths as P


def _pick_event_type(*names):
    """兼容不同 AstrBot 版本的 EventMessageType 成员名，最后兜底 ALL。"""
    et = getattr(filter, "EventMessageType", None)
    if et is None:
        return None
    for n in names:
        t = getattr(et, n, None)
        if t is not None:
            return t
    return getattr(et, "ALL", None)


_GROUP_ET = _pick_event_type("GROUP_MESSAGE", "GROUP", "ALL")
_PRIVATE_ET = _pick_event_type("PRIVATE_MESSAGE", "FRIEND_MESSAGE", "FRIEND", "ALL")


def _load_alloc():
    try:
        spec = _ilu.spec_from_file_location(
            "astrbot_plugin_memgrow_alloc", os.path.join(P.BASE, "alloc.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


_ALLOC = _load_alloc()

# 同作者的 lite 插件：装在一起会与本插件抢同名指令（实测条数）
LITE_PLUGINS = {
    "astrbot_plugin_diary_lite": ("日记", 5),
    "astrbot_plugin_evo_lite": ("进化/记忆", 5),
    "astrbot_plugin_persona_stabilizer": ("人格", 4),
    "astrbot_plugin_chat_in_lite": ("接话", 1),
}
VERSION = "0.1.59"
# 本版按需求隐藏入口（代码保留，方便以后恢复）
PANEL_WRITE_ENABLED = False
EMBED_TIMEOUT = 3.0
FACT_MIN = 4
FACT_MAX = 80

# 当前真实存在的注入/统计键：加载状态时过滤掉已删除模块（search/image/flow/time 等）的残留
_STAT_KEYS = {"persona", "persona_reminder", "profile", "reply_style", "self",
              "sender_tag", "topic", "memory", "mood", "handoff",
              "care", "care_material"}
# 当前真实存在的模型调用用途
_LLM_KEYS = {"mood", "diary_chunk", "diary_merge", "diary", "weekly",
             "persona_judge", "persona_gen", "evo", "style_judge",
             "persona_diff", "memory_review", "profile", "diary_handoff", "dream",
             "reflect",
             "entity_extract", "relevance_judge", "session_summary"}


class _Err:
    """计数 + 限流日志 + 明细记录：插件不抛异常，但让失败可见、可查、可分級。

    - n[key] / _last[key]：兼容旧的计数与限流
    - info[key]：{n, first, last, msg} 供 /cf_status、/cf_check、面板使用
    - level_for(key)：按 key 前缀分级（critical / warn / info）
    """
    _CRITICAL_PREFIX = ("store", "restore", "backup", "repair", "db_")
    _WARN_PREFIX = ("llm", "mood", "embed", "localemb", "inject", "wake",
                    "chatin", "recall", "persona", "diary_mirror", "embed_")

    def __init__(self):
        self.n = {}
        self._last = {}
        self.info = {}

    @classmethod
    def level_for(cls, key: str) -> str:
        k = str(key or "").lower()
        if any(k.startswith(pref) for pref in cls._CRITICAL_PREFIX):
            return "critical"
        if any(k.startswith(pref) for pref in cls._WARN_PREFIX):
            return "warn"
        return "info"

    def hit(self, key, exc=None, warn=True):
        try:
            self.n[key] = self.n.get(key, 0) + 1
        except Exception:
            pass
        now = time.time()
        try:
            rec = self.info.get(key)
            if rec is None:
                rec = {"n": 0, "first": now, "last": 0.0, "msg": ""}
                self.info[key] = rec
            rec["n"] = int(rec.get("n") or 0) + 1
            rec["last"] = now
            if exc is not None:
                rec["msg"] = str(exc)[:160]
            if len(self.info) > 300:
                # 只保留最近活跃的 200 个键，防无限增长
                keep = sorted(self.info.items(),
                              key=lambda kv: float(kv[1].get("last") or 0),
                              reverse=True)[:200]
                self.info = dict(keep)
        except Exception:
            pass
        if warn and now - self._last.get(key, 0) >= 3600:
            self._last[key] = now
            if exc is not None:
                logger.warning(f"[memgrow] 静默失败 {key}：{exc!r}")
            else:
                logger.warning(f"[memgrow] 静默失败 {key}")
        else:
            if exc is not None:
                logger.debug(f"[memgrow] 静默失败 {key}（累计 {self.n.get(key,0)}）：{exc!r}")
            else:
                logger.debug(f"[memgrow] 静默失败 {key}（累计 {self.n.get(key,0)}）")

    def summary(self, limit: int = 8):
        """按级别排序的失败摘要：[{key, level, n, last, msg}]。"""
        out = []
        try:
            for key, rec in self.info.items():
                out.append({"key": key, "level": self.level_for(key),
                            "n": int(rec.get("n") or 0),
                            "last": float(rec.get("last") or 0),
                            "first": float(rec.get("first") or 0),
                            "msg": str(rec.get("msg") or "")})
            rank = {"critical": 0, "warn": 1, "info": 2}
            out.sort(key=lambda x: (rank.get(x["level"], 3), -x["n"]))
        except Exception:
            pass
        return out[:max(1, int(limit or 8))]


_err = _Err()


class LLMError(RuntimeError):
    """统一的模型调用失败。"""


def _short_text(t: str) -> str:
    t = str(t or "").strip()
    part = re.split(r"[，。；,;！!？?]", t)[0].strip()
    return (part or t)[:20]


def _norm_text(s: str) -> str:
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", s or "").lower()

# 场景预设：/cf_preset <名字> 一键套用（只改行为开关与常用参数，不动 owner_ids/备份路径等）
PRESETS = {
    "lite": {
        "desc": "默认轻量：只留日记/进化/记忆/人格，打扰和花钱的都关",
        "set": {"chatin_enable": False, "mood_enable": False,
                "antitemplate_enable": False,
                "memory_embedding_enable": False, "memory_recall_always": False,
                "memory_review_enable": False, "diary_weekly_enable": False,
                "memory_mmr_enable": True},
    },
    "private": {
        "desc": "私聊长期助手：每轮都查记忆、等语义、画像全开",
        "set": {"memory_recall_enable": True, "memory_recall_always": True,
                "memory_embedding_enable": True, "memory_embed_wait": True,
                "profile_inject_enable": True, "memory_user_isolation": False,
                "chatin_enable": False},
    },
    "group": {
        "desc": "群聊陪伴：开接话、按人隔离、字面召回",
        "set": {"chatin_enable": True, "memory_user_isolation": True,
                "memory_umo_isolation": True, "memory_recall_always": False,
                "memory_embedding_enable": False, "mood_enable": False},
    },
    "save": {
        "desc": "成本敏感：只字面召回、进化拉长、关审查与画像",
        "set": {"memory_recall_always": False, "memory_embedding_enable": False,
                "memory_review_enable": False, "profile_auto_build_enable": False,
                "evo_rounds": 80, "evo_hours": 48, "memory_dedup_enable": False},
    },
    "minimal": {
        "desc": "做减法：只留记忆+人格（本地、零额外模型调用），"
                "关掉判读/实体/摘要/日记/审核/画像/矛盾扫描",
        "set": {
            "mood_enable": False,
            "mood_care_enable": False,
            "mood_care_material_enable": False,
            "entity_llm_enable": False,
            "session_summary_enable": False,
            "stage_summary_enable": False,
            "diary_enable": False,
            "diary_weekly_enable": False,
            "diary_handoff_enable": False,
            "memory_review_enable": False,
            "profile_auto_build_enable": False,
            "notify_enable": False,
            "memory_conflict_scan_enable": False,
            "memory_embedding_enable": False,
            "persona_judge_enable": False,
            "persona_style_mode": "local",
            "memory_recall_always": True,
            "memory_recall_max": 4,
            "memory_recall_chars": 240,
            "memory_dedup_enable": True,
            "antitemplate_enable": True,
            "reply_delay_enable": True,
            "evo_rounds": 200,
            "evo_hours": 72,
            "tools_enable": True,
        },
    },
    "phone": {
        "desc": "手机挂机省钱：关语义/判读/实体/摘要，接话限量，注入按权重"
                "（适合 8GB 手机 + 按量计费模型）",
        "set": {
            "memory_embedding_enable": False,
            "mood_enable": False,
            "mood_care_enable": False,
            "mood_care_material_enable": False,
            "entity_llm_enable": False,
            "session_summary_enable": False,
            "stage_summary_enable": False,
            "memory_review_enable": False,
            "diary_handoff_enable": False,
            "profile_auto_build_enable": False,
            "notify_enable": False,
            "inject_alloc": "percent",
            "memory_recall_always": True,
            "memory_recall_max": 4,
            "memory_recall_chars": 240,
            "memory_candidate_cap": 1500,
            "memory_dedup_enable": True,
            "memory_mmr_enable": True,
            "memory_time_range_enable": True,
            "chatin_enable": True,
            "chatin_daily": 3,
            "chatin_cooldown": 30,
            "chatin_prob": 20,
            "chatin_relevance_enable": True,
            "chatin_relevance_threshold": 55,
            "antitemplate_enable": True,
            "reply_delay_enable": True,
            "evo_rounds": 60,
            "evo_hours": 24,
            "backup_keep": 5,
            "tools_enable": True,
        },
    },
}

