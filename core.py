# -*- coding: utf-8 -*-
"""共享常量与工具函数：被 main.py 与各 mixin 模块 import。"""
import importlib.util as _ilu
import os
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

from .memgrow_core import paths as P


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
            "astrbot_plugin_memgrow_alloc", os.path.join(P.BASE, "memgrow_core", "alloc.py"))
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


_ALLOC = _load_alloc()

from .memgrow_core.base import (  # noqa: F401  (re-export for adapter/backcompat)
    LITE_PLUGINS, VERSION, PANEL_WRITE_ENABLED, EMBED_TIMEOUT,
    FACT_MIN, FACT_MAX, _STAT_KEYS, _LLM_KEYS,
    _Err, LLMError, _short_text, _norm_text, _err,
)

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

