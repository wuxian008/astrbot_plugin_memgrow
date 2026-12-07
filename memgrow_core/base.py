# -*- coding: utf-8 -*-
"""记忆养成核心基础：无 AstrBot import 的常量、错误计数与文本工具。"""

import importlib.util as _ilu
import os
import re
import time

class _LoggerProxy:
    """宿主注入的 logger 代理。

    市场规范要求插件只能用 astrbot.api 的 logger；core 不直接 import
    AstrBot，也不使用 Python 内置 logging。main.py 导入时注入宿主 logger。
    """

    __slots__ = ("_target",)

    def __init__(self):
        self._target = None

    def bind(self, target):
        self._target = target

    def _call(self, level, msg, *args, **kwargs):
        fn = getattr(self._target, level, None) if self._target else None
        if fn:
            return fn(msg, *args, **kwargs)

    def debug(self, msg, *args, **kwargs):
        return self._call("debug", msg, *args, **kwargs)

    def info(self, msg, *args, **kwargs):
        return self._call("info", msg, *args, **kwargs)

    def warning(self, msg, *args, **kwargs):
        return self._call("warning", msg, *args, **kwargs)

    def warn(self, msg, *args, **kwargs):
        return self._call("warning", msg, *args, **kwargs)

    def error(self, msg, *args, **kwargs):
        return self._call("error", msg, *args, **kwargs)

    def exception(self, msg, *args, **kwargs):
        return self._call("exception", msg, *args, **kwargs)

    def critical(self, msg, *args, **kwargs):
        return self._call("critical", msg, *args, **kwargs)


logger = _LoggerProxy()


def set_logger(target):
    logger.bind(target)


def _load_alloc():
    try:
        path = os.path.join(os.path.dirname(__file__), "alloc.py")
        spec = _ilu.spec_from_file_location("memgrow_core_alloc", path)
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
VERSION = "0.20.1"
PANEL_WRITE_ENABLED = False
EMBED_TIMEOUT = 3.0
FACT_MIN = 4
FACT_MAX = 80

_STAT_KEYS = {"persona", "persona_reminder", "profile", "reply_style", "self",
              "sender_tag", "topic", "memory", "mood", "handoff",
              "care", "care_material"}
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

_err = _Err()
