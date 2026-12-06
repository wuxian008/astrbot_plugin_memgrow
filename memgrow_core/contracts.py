# -*- coding: utf-8 -*-
"""核心与适配器之间的稳定契约；不依赖任何平台框架。"""
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class TurnInput:
    """适配器翻译后的一轮输入；核心只认这个，不认 event/req。"""
    turn_id: str
    session_id: str
    user_id: str
    group_id: str = ""
    is_owner: bool = False
    is_group: bool = False
    user_text: str = ""
    context_len: int = 0
    context_kind: str = "message"   # message / turn / token
    reset_signal: str = "unknown"   # explicit / inferred / none / unknown
    source: str = "user"            # user / cron / tool / retry
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ReplyRecord:
    turn_id: str
    session_id: str
    user_id: str
    reply_text: str
    source: str = "chat"
    meta: dict[str, Any] = field(default_factory=dict)


class CoreHost(Protocol):
    """宿主必须提供的能力；不要求是 AstrBot。"""

    cfg: dict
    store: Any
    facts: list

    async def llm(self, task: str, prompt: str, system: str = "", **kw): ...
    async def task_provider(self, task: str, umo: str | None = None): ...
    def spawn(self, coro): ...
    def inject(self, req, key: str, text: str, **kw): ...
    def t(self, key: str, default: str = "") -> str: ...
