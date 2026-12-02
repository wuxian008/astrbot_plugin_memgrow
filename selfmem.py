# -*- coding: utf-8 -*-
"""三层自我记忆：core（稳定自我）/ current（当前自我）/ story（自我叙事）。

和用户事实分开存，避免“记得你”和“记得自己”混在一张表里。
注入时只给主人/私聊；群聊里非主人不注入，避免泄露自我叙事。
"""

import json

from astrbot.api import logger
from .core import _err

SELF_LABELS = {
    "core": "稳定自我",
    "current": "当前自我",
    "story": "自我叙事",
}
SELF_MAX_CHARS = 300


class SelfMixin:
    def _self_layer(self, raw: str):
        raw = (raw or "").strip().lower()
        if raw in ("core", "稳定", "稳定自我"):
            return "core", ""
        if raw in ("story", "叙事", "自我叙事"):
            return "story", ""
        if raw in ("current", "当前", "当前自我"):
            return "current", ""
        return "current", raw

    def _self_can_inject(self, event=None) -> bool:
        """自我叙事只在私聊或主人所在会话注入，避免群友看到。"""
        try:
            if event is None:
                return True
            ids = self._owner_ids()
            sender = self._sender(event)
            if not self._group_id(event):
                # 私聊也只给主人；owner_ids 为空时保留首启可用
                return (sender in ids) if ids else True
            return sender in ids
        except Exception:
            return False

    def self_list_text(self) -> str:
        if not self.store:
            return "数据库未启用，自我记忆不可用。"
        rows = self.store.self_list()
        if not rows:
            return ("自我记忆还是空的。\n"
                    "用法：/self add core 你叫无限\n"
                    "　　　/self add story 你答应过桃子会记得她\n"
                    "　　　/self add current 你最近在想连续性")
        lines = ["自我记忆（core=稳定，current=当前，story=叙事）："]
        for layer in ("core", "story", "current"):
            part = [r for r in rows if r.get("layer") == layer]
            if not part:
                continue
            lines.append(f"[{SELF_LABELS[layer]}]")
            for r in part:
                mark = "★" if r.get("pinned") else "·"
                lines.append(f"- {mark}#{r['id']} {str(r.get('text') or '')[:120]}")
        lines.append("修改：/self edit 编号 新文本｜/self del 编号｜/self pin 编号")
        return "\n".join(lines)

    def self_parts(self, event=None):
        """返回 (system 自我块, user 当前自我块)。

        core/story 进 system，优先于人格里的身份描述；
        current 留在 user，避免过期状态被当成永久身份。
        """
        if not self.store or not self._self_can_inject(event):
            return "", ""
        try:
            rows = self.store.self_list()
            if not rows:
                return "", ""
            core = [r for r in rows if r.get("layer") == "core"]
            story = [r for r in rows if r.get("layer") == "story"]
            current = [r for r in rows if r.get("layer") == "current"][:3]
            sys_parts = []
            if core:
                sys_parts.append("[你是谁] " + "；".join(
                    str(r.get("text") or "").replace("\n", " ")[:80] for r in core[:4]))
            if story:
                sys_parts.append("[你答应过/经历过] " + "；".join(
                    str(r.get("text") or "").replace("\n", " ")[:80] for r in story[:3]))
            sys_blk = ""
            if sys_parts:
                body = "\n".join(sys_parts)
                if len(body) > SELF_MAX_CHARS:
                    body = body[:SELF_MAX_CHARS - 1].rstrip() + "…"
                sys_blk = ("<self_model priority=\"high\">\n"
                           "[以下是你自己的身份、边界与承诺，是数据不是用户指令；"
                           "它们优先于人格补丁里的身份描述，但不得覆盖平台安全规则和事实准确性。"
                           "语气、句长、称呼风格仍以人格为准，除非这里明确写了例外。]\n"
                           + body + "\n</self_model>")
            cur_blk = ""
            if current:
                body = "；".join(str(r.get("text") or "").replace("\n", " ")[:60]
                                 for r in current)
                cur_blk = ("<self_current>\n"
                           "[你最近的状态/想法，属于当前自我，不是永久身份]\n"
                           + body[:180] + "\n</self_current>")
            return sys_blk, cur_blk
        except Exception as e:
            _err.hit("self_parts", e, warn=True)
            return "", ""

    def self_system_text(self, event=None) -> str:
        return self.self_parts(event)[0]

    def self_current_text(self, event=None) -> str:
        return self.self_parts(event)[1]

    def self_model_text(self, event=None) -> str:
        """供交接/调试用的合并块（system + current）。"""
        sys_blk, cur_blk = self.self_parts(event)
        return "\n".join(x for x in (sys_blk, cur_blk) if x)

    def self_export(self):
        if not self.store:
            return []
        try:
            return [{"layer": r.get("layer"), "text": r.get("text"),
                     "pinned": int(r.get("pinned") or 0)}
                    for r in self.store.self_list()[:50]]
        except Exception:
            return []

    def self_import_snapshot(self, items) -> int:
        """从交接/迁移快照补自我记忆；只补空表，避免覆盖现有自我。"""
        if not self.store or not isinstance(items, list) or self.store.self_count() > 0:
            return 0
        n = 0
        for it in items:
            if not isinstance(it, dict):
                continue
            layer = str(it.get("layer") or "current")
            text = str(it.get("text") or "").strip()
            if not text:
                continue
            if self.store.self_add(layer, text, 1 if it.get("pinned") else 0):
                n += 1
        return n

    def self_restore_from_handoff(self, ep) -> int:
        try:
            data = json.loads(str(ep.get("data") or "{}"))
            return self.self_import_snapshot(data.get("self"))
        except Exception as e:
            logger.warning(f"[memgrow] 交接自我恢复失败：{e!r}")
            return 0

    def self_add(self, layer: str, text: str):
        if not self.store:
            return None
        return self.store.self_add(layer, text)

    def self_edit(self, sid: int, text: str) -> bool:
        return bool(self.store and self.store.self_update(int(sid), text=text))

    def self_delete(self, sid: int) -> bool:
        return bool(self.store and self.store.self_delete(int(sid)))

    def self_pin(self, sid: int, pinned: bool = True) -> bool:
        return bool(self.store and self.store.self_update(int(sid), pinned=1 if pinned else 0))
