# -*- coding: utf-8 -*-
"""管理类指令与面板直连写（CacheFirst 的一部分，由 main.py 混入）。

main.py 只保留 @filter 装饰器和薄包装，处理体都在这里，
便于 main.py 不再无限膨胀。
"""

import asyncio
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from .memgrow_core import paths as P
from .memgrow_core import backup_crypto
from .memgrow_core.store import Store
from .core import _err, Comp, _short_text, PANEL_WRITE_ENABLED

# 面板直连写（AstrBot ≥4.24 的 Plugin Pages Web API）：旧版本没有，守卫导入
try:
    from astrbot.api.web import request, json_response, error_response
except Exception:
    request = None
    json_response = None
    error_response = None


class AdminMixin:

    async def _tool_memory_related_impl(self, event: AstrMessageEvent, query: str) -> str:
        """查与关键词相关的记忆（共现图谱：历史上常一起被召回的事实）。

    Args:
            query(string): 关键词或人名，例如「咖啡」「张三」
        """
        if not self._tool_allowed(event):
            return self._tool_err("forbidden", "此工具仅限主人使用")
        q = (query or "").strip()
        if not q:
            return self._tool_err("empty_query", "查询为空")
        out = self._memory_links_text(q, limit=8)
        if not out:
            return self._tool_ok([], f"没有找到与「{q}」相关的记忆")
        return self._tool_ok(out.splitlines())


    def _do_fact_delete(self, fid: int) -> bool:
        """删除一条事实（命令与面板直连写共用）：删库/内存、重建索引、记事件、刷面板。"""
        if getattr(self, "_restoring", False):
            return False
        try:
            if self.store:
                self.store.delete_fact(int(fid))
                f = next((x for x in self.facts if int(x.get("id") or 0) == int(fid)), None)
                if f is not None:
                    self._index_remove(f)
                    try:
                        self.facts.remove(f)
                    except ValueError:
                        pass
                self._schedule_status_write()
                self._log_event(f"删除记忆 #{fid}")
                return True
            before = len(self.facts)
            self.facts = [f for f in self.facts if int(f.get("id") or 0) != int(fid)]
            if len(self.facts) < before:
                self._rebuild_index()
                self._schedule_status_write()
                self._log_event(f"删除记忆 #{fid}")
                return True
            return False
        except Exception as e:
            _err.hit("_do_fact_delete", e, warn=True)
            return False


    def _do_fact_downrank(self, fid: int):
        """给一条事实降权（×0.5，下限 0.2），返回新权重；没找到返回 None。"""
        if getattr(self, "_restoring", False):
            return None
        try:
            f = next((x for x in self.facts if int(x.get("id") or 0) == int(fid)), None)
            if not f:
                return None
            new_w = max(0.2, float(f.get("w") or 1.0) * 0.5)
            f["w"] = new_w
            if self.store and f.get("id"):
                self.store.update_fact(f["id"], w=new_w)
            self._log_event(f"降权记忆 #{fid}")
            self._schedule_status_write()
            return new_w
        except Exception as e:
            _err.hit("_do_fact_downrank", e, warn=True)
            return None


    def _webui_write_allowed(self, username: str = "") -> bool:
        """面板直连写鉴权：开关 + 可选用户名白名单（框架已做登录会话鉴权）。"""
        try:
            if not bool(self.cfg.get("webui_write_enable", False)):
                return False
            admins = {x.strip() for x in
                      str(self.cfg.get("webui_admin_users") or "").split(",")
                      if x.strip()}
            if not admins:
                return True        # 未配白名单：信任面板登录会话（框架已鉴权）
            return (username or "").strip() in admins
        except Exception:
            return False


    def review_apply(self, rid: int):
        """应用一条待审建议，返回 (ok, msg)。供命令与面板共用。"""
        try:
            row = self.store.get_review(int(rid)) if self.store else None
            if not row or row.get("status") != "pending":
                return False, "没有这条待审建议（可能已处理）"
            ok, msg = self._apply_review(row)
            if not ok:
                return False, msg
            self.store.set_review(rid, "approved")
            self._db_stats_cache = (0.0, {})
            self._schedule_status_write()
            return True, msg
        except Exception as e:
            _err.hit("review_apply", e, warn=True)
            return False, "应用失败"

    def review_batch(self, action: str, ids=None):
        """批量通过/忽略；ids 为空表示全部待审。返回 (成功数, 失败数, 明细)。"""
        try:
            if not self.store:
                return 0, 0, "数据库未启用"
            if ids:
                rows = []
                for i in list(ids)[:200]:
                    try:
                        r = self.store.get_review(int(i))
                    except Exception:
                        r = None
                    if r and r.get("status") == "pending":
                        rows.append(r)
            else:
                rows = self.store.pending_reviews(50)
            ok_n, bad_n, msgs = 0, 0, []
            for r in rows:
                rid = int(r.get("id") or 0)
                if action == "approve":
                    ok, msg = self.review_apply(rid)
                else:
                    ok, msg = self.review_reject(rid)
                if ok:
                    ok_n += 1
                else:
                    bad_n += 1
                    if len(msgs) < 3:
                        msgs.append(f"#{rid} {msg}")
            return ok_n, bad_n, "；".join(msgs)
        except Exception as e:
            _err.hit("review_batch", e, warn=True)
            return 0, 0, "批量处理失败"

    def review_reject(self, rid: int):
        """忽略一条待审建议，返回 (ok, msg)。"""
        try:
            row = self.store.get_review(int(rid)) if self.store else None
            if not row or row.get("status") != "pending":
                return False, "没有这条待审建议（可能已处理）"
            self.store.set_review(rid, "rejected")
            self._db_stats_cache = (0.0, {})
            self._schedule_status_write()
            return True, "已忽略"
        except Exception as e:
            _err.hit("review_reject", e, warn=True)
            return False, "忽略失败"

    async def _web_review_approve(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            rid = int(payload.get("id") or 0)
        except Exception:
            return error_response("缺少 id", status_code=400)
        ok, msg = self.review_apply(rid)
        return json_response({"ok": ok, "msg": msg}) if ok \
            else error_response(msg, status_code=404)

    async def _web_review_batch(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            action = str(payload.get("action") or "").strip()
            ids = payload.get("ids") or None
        except Exception:
            return error_response("缺少参数", status_code=400)
        if action not in ("approve", "reject"):
            return error_response("action 只能是 approve/reject", status_code=400)
        ok_n, bad_n, detail = self.review_batch(action, ids)
        return json_response({"ok": True, "applied": ok_n, "failed": bad_n,
                              "detail": detail})

    async def _web_review_reject(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            rid = int(payload.get("id") or 0)
        except Exception:
            return error_response("缺少 id", status_code=400)
        ok, msg = self.review_reject(rid)
        return json_response({"ok": ok, "msg": msg}) if ok \
            else error_response(msg, status_code=404)

    async def _web_fact_delete(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            fid = int(payload.get("id") or 0)
        except Exception:
            return error_response("缺少 id", status_code=400)
        if not fid:
            return error_response("缺少 id", status_code=400)
        ok = self._do_fact_delete(fid)
        return json_response({"ok": ok, "id": fid}) if ok \
            else error_response("没找到这条记忆", status_code=404)


    async def _web_fact_archive(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            fid = int(payload.get("id") or 0)
        except Exception:
            return error_response("缺少 id", status_code=400)
        if not fid:
            return error_response("缺少 id", status_code=400)
        n = self._archive_facts(fid=fid)
        return json_response({"ok": True, "changed": n, "id": fid})


    async def _web_fact_downrank(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            fid = int(payload.get("id") or 0)
        except Exception:
            return error_response("缺少 id", status_code=400)
        if not fid:
            return error_response("缺少 id", status_code=400)
        w = self._do_fact_downrank(fid)
        return json_response({"ok": w is not None, "w": w, "id": fid}) \
            if w is not None else error_response("没找到这条记忆", status_code=404)


    def _memory_rel_text(self, kw: str, limit: int = 8) -> str:
        """实体/关系多跳查询：直接命中 → 同标签事实 → 共现图谱 BFS 多跳。

        图谱部分沿 fact_links 共现边做加权 BFS（最多 memory_rel_max_hops 跳），
        按「跳数优先、边权次之」排序，能答「他同事里谁养猫」这类多跳问题。
        """
        if not kw:
            return ""
        by_text = [f for f in self.facts if not f.get("stale") and not f.get("archived")
                   and not f.get("sensitive") and kw in str(f.get("text") or "")]
        lines = []
        for f in sorted(by_text, key=lambda x: self._fact_w(x), reverse=True)[:limit]:
            lines.append(f"- [直接] {str(f.get('short') or f.get('text') or '')[:40]}")
        ids_done = {int(f["id"]) for f in by_text if f.get("id")}
        if self.store:
            try:
                for f in self.store.facts_by_tag(kw, limit, exclude_ids=ids_done):
                    if f.get("sensitive"):
                        continue
                    lines.append(f"- [标签] {str(f.get('short') or f.get('text') or '')[:40]}")
                    ids_done.add(int(f["id"]))
                if len(lines) < limit:
                    for t, _c in self.store.tags_of(list(ids_done), 12):
                        if t == kw:
                            continue
                        for f in self.store.facts_by_tag(t, 3, exclude_ids=ids_done):
                            if f.get("sensitive"):
                                continue
                            lines.append(f"- [经由「{t}」] "
                                         f"{str(f.get('short') or f.get('text') or '')[:40]}")
                            ids_done.add(int(f["id"]))
            except Exception as e:
                _err.hit("_memory_rel_text", e, warn=True)
        # ---- 图谱多跳 BFS：沿共现边遍历，补标签路径覆盖不到的关系 ----
        if self.store and len(lines) < limit + 2:
            try:
                hops = min(4, max(1, int(self.cfg.get("memory_rel_max_hops", 2) or 2)))
                seeds = {int(f["id"]) for f in by_text if f.get("id")}
                if seeds:
                    edges = self.store.link_edges(50000)
                    adj = {}
                    for a, b, w in edges:
                        adj.setdefault(a, []).append((b, w))
                        adj.setdefault(b, []).append((a, w))
                    dist = {s: 0 for s in seeds}
                    weight = {s: 0.0 for s in seeds}
                    frontier = list(seeds)
                    for _d in range(1, hops + 1):
                        nxt = []
                        for node in frontier:
                            for nb, w in adj.get(node, ()):
                                new_w = float(weight.get(node, 0.0)) + w
                                if nb in dist:
                                    if new_w > float(weight.get(nb, 0.0)):
                                        weight[nb] = new_w
                                    continue
                                dist[nb] = _d
                                weight[nb] = new_w
                                nxt.append(nb)
                        frontier = nxt
                    hits = [(nb, d, float(weight.get(nb, 0.0)))
                            for nb, d in dist.items() if nb not in ids_done and d > 0]
                    hits.sort(key=lambda x: (x[1], -x[2]))
                    by_id = {int(f["id"]): f for f in self.facts}
                    for nb, d, _w in hits:
                        f = by_id.get(nb)
                        if not f or f.get("stale") or f.get("archived") \
                                or f.get("sensitive"):
                            continue
                        lines.append(f"- [图谱·{d}跳] "
                                     f"{str(f.get('short') or f.get('text') or '')[:40]}")
                        ids_done.add(nb)
            except Exception as e:
                _err.hit("_memory_rel_bfs", e, warn=True)
        return "\n".join(lines[:limit + 6])

    async def _cmd_memory_rel(self, event: AstrMessageEvent, keyword: str = ""):
        if not self._cmd_allowed(event, "memory_rel"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        kw = (keyword or "").strip()
        if not kw:
            yield event.plain_result("用法：/memory_rel 关键词（人名/关系词，如 /memory_rel 张三 或 /memory_rel 同事）")
            return
        out = self._memory_rel_text(kw)
        yield event.plain_result(out or f"没有和「{kw}」相关的事实。")

    async def _cmd_cf_export(self, event: AstrMessageEvent, arg: str = ""):
        """完整导出 = 一份标准备份（记忆库/状态/日记/日志全部在内）。"""
        if not self._cmd_allowed(event, "cf_export"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        out, size, _keep = await self.backup_now()
        if not out:
            yield event.plain_result("导出失败，请查看日志。")
            return
        self._log_event("完整导出（备份）完成")
        try:
            yield event.plain_result(
                f"已导出到 {out}（{size} 字节，含记忆库/状态/日记/日志）")
            if Comp is not None and hasattr(Comp, "File"):
                try:
                    yield event.chain_result(
                        [Comp.File(file=out, name=os.path.basename(out))])
                except Exception as e:
                    yield event.plain_result(f"文件发送失败（{e!r}），请去数据目录自取。")
        except Exception as e:
            yield event.plain_result(f"已导出到 {out}（发送文件失败：{e!r}）")

    async def _cmd_cf_import(self, event: AstrMessageEvent, arg: str = ""):
        """从备份 zip 完整导入：记忆库 + 状态 + 日记/日志文件（内存态重启后生效）。"""
        if not self._cmd_allowed(event, "cf_import"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        if not self.store:
            yield event.plain_result("数据库未启用，无法导入。")
            return
        if getattr(self, "_restoring", False):
            yield event.plain_result("正在恢复/导入/回滚中，完成后再试。")
            return
        bdir = (str(self.cfg.get("backup_path") or "").strip()
                or os.path.join(P.data, "backups"))
        a = (arg or "").strip().lower()
        files = sorted((f for f in os.listdir(bdir)
                        if f.endswith((".zip", ".enc"))
                        and (f.startswith("memgrow_")
                             or f.startswith("cache_first_"))),
                       reverse=True)
        if a in ("list", "ls", ""):
            if not files:
                yield event.plain_result(f"{bdir} 下没有备份。")
            else:
                yield event.plain_result("可用备份（/cf_import 文件名 导入；🔒=加密）：\n"
                                         + "\n".join(
                                             ("- 🔒 " if f.endswith(".enc") else "- ") + f
                                             for f in files[:12]))
            return
        target = a if (a.endswith((".zip", ".enc")) and a in files) \
            else next((f for f in files if a in f), None)
        if target is None:
            yield event.plain_result("没找到这个备份（/cf_import list 看列表）。")
            return
        path = os.path.join(bdir, target)
        tmp_dec = None
        if target.endswith(".enc"):
            password = str(self.cfg.get("backup_password") or "").strip()
            if not password:
                yield event.plain_result("这份备份已加密：先 /cf_set backup_password 密码（与备份时一致）再导入。")
                return
            tmp_dec = os.path.join(P.data, f".memgrow-import-{time.time_ns()}.zip")
            if not await asyncio.to_thread(backup_crypto.decrypt_file,
                                           path, tmp_dec, password):
                yield event.plain_result("解密失败：密码不对，或文件已损坏。")
                return
            path = tmp_dec
        tmp_dir = ""
        try:
            with zipfile.ZipFile(path) as z:
                if "memory.db" not in z.namelist():
                    yield event.plain_result("这份备份里没有 memory.db，无法导入。")
                    return
                tmp_dir = os.path.join(P.data, f".import-{time.time_ns()}")
                z.extractall(tmp_dir)
            pre, _ps, _pk = await self.backup_now()
            if not pre:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                yield event.plain_result(
                    "导入前自动备份失败（磁盘不足/目录不可写/加密失败），已中止。\n"
                    "请先 /cf_backup 成功，或检查 backup_path 后再试。")
                return
            self._restoring = True
            db_replaced = False
            try:
                n = await asyncio.to_thread(
                    self.store.restore_from_db, os.path.join(tmp_dir, "memory.db"))
                db_replaced = True
                # 状态与日记/日志文件恢复（原子替换）
                for name in ("state.json", "persona_candidate.txt", "conflicts.log"):
                    src = os.path.join(tmp_dir, name)
                    if os.path.exists(src):
                        os.replace(src, os.path.join(P.data, name))
                for sub in ("diaries", "logs", "turns"):
                    src = os.path.join(tmp_dir, sub)
                    if os.path.isdir(src):
                        dst = os.path.join(P.data, sub)
                        os.makedirs(dst, exist_ok=True)
                        # 完整导入应还原到备份时点：日记/轮次里备份没有的旧文件
                        # 不能继续留着，否则恢复旧库后仍会读到恢复后的日记。
                        if sub in ("diaries", "turns"):
                            for fn in os.listdir(dst):
                                if fn.endswith((".md", ".jsonl")):
                                    try:
                                        os.remove(os.path.join(dst, fn))
                                    except Exception:
                                        pass
                        for fn in os.listdir(src):
                            os.replace(os.path.join(src, fn), os.path.join(dst, fn))
            finally:
                self._restoring = False
                try:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:
                    pass
            self._reload_all()
            self._db_stats_cache = (0.0, {})
            self._log_event(f"从备份 {target} 完整导入（{n} 条事实）")
            self._schedule_status_write()
            yield event.plain_result(
                f"已从 {target} 完整导入（{n} 条事实，含状态/日记文件）。\n"
                "人格、提醒等内存状态在重启后生效；导入前的状态已自动备份。")
        except Exception as e:
            self._restoring = False
            # 库已经替换、但后面搬文件失败时，必须把内存态重载到新库，
            # 否则面板/指令会拿旧 id 操作新事实，造成误删误改
            if db_replaced:
                try:
                    self._reload_all()
                    self._db_stats_cache = (0.0, {})
                except Exception as e2:
                    _err.hit("cf_import_reload", e2, warn=True)
            if tmp_dir:
                try:      # 失败时也清掉解压目录，避免大备份残留占空间
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:
                    pass
            yield event.plain_result(
                f"导入失败：{e!r}" + ("\n数据库已替换，内存已重新加载；"
                                      "state/日记等文件可能只恢复了一部分。"
                                      if db_replaced else ""))
        finally:
            if tmp_dec and os.path.exists(tmp_dec):
                try:
                    os.remove(tmp_dec)
                except Exception:
                    pass

    def _do_fact_edit(self, fid: int, text: str):
        """编辑一条事实文本（命令与面板直连写共用）：重算 key/有效期/事件日，清向量。

        返回 (ok, errmsg)。
        """
        t = self._clean_fact(text)
        if not self._fact_ok(t):
            return False, "长度需 4-80 字，且不能是推测或问句。"
        if getattr(self, "_restoring", False):
            return False, "记忆正在恢复中，稍后再试。"
        f = next((x for x in self.facts if int(x.get("id") or 0) == int(fid)), None)
        in_mem = f is not None
        if f is None and self.store:
            f = self.store.fact(int(fid))
        if not f:
            return False, f"没找到 #{fid}。"
        if self.store:
            try:
                key = self._fact_key_for(t, str(f.get("scope") or ""),
                                         str(f.get("uid") or ""),
                                         str(f.get("umo") or ""))
                self.store.add_history(f, "被编辑")
                self.store.replace_fact(int(fid), t, _short_text(t), key,
                                        self._parse_valid_until(t),
                                        self._event_day(t))
            except Exception as e:
                _err.hit("_do_fact_edit", e, warn=True)
                return False, f"写入失败：{e!r}"
        if in_mem:
            self._index_remove(f)
        f["text"] = t
        f["short"] = _short_text(t)
        f["valid_until"] = self._parse_valid_until(t)
        f["event_day"] = self._event_day(t)
        if in_mem:
            self._index_add(f)
        else:
            self._reload_facts()
        if self.store:
            try:
                self.store.set_fact_tags(int(fid), self._tags_for(t))
            except Exception as e:
                _err.hit("set_fact_tags", e, warn=False)
            self._maybe_extract_entities(int(fid), t, str(f.get("uid") or ""))
        self._log_event(f"编辑记忆 #{fid}")
        self._schedule_status_write()
        return True, ""

    async def _cmd_memory_edit(self, event: AstrMessageEvent, arg: str = ""):
        if not self._cmd_allowed(event, "memory_edit"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        parts = (arg or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[0].isdigit():
            yield event.plain_result("用法：/memory_edit 编号 新文本")
            return
        ok, err = self._do_fact_edit(int(parts[0]), parts[1])
        yield event.plain_result(
            f"已更新 #{parts[0]}：{self._clean_fact(parts[1])}" if ok else err)

    async def _web_fact_edit(self):
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            fid = int(payload.get("id") or 0)
            text = str(payload.get("text") or "")
        except Exception:
            return error_response("缺少 id/text", status_code=400)
        if not fid or not text:
            return error_response("缺少 id/text", status_code=400)
        ok, err = self._do_fact_edit(fid, text)
        return json_response({"ok": ok, "id": fid}) if ok \
            else error_response(err, status_code=400)

    async def _web_fact_recall_test(self):
        """只读召回调试端点（面板调试框用；同样要求面板直连写开关）。

        兼容 GET 查询参数与 POST JSON 两种传参（bridge 的 endpoint 不允许带 query）。
        """
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        text = ""
        try:
            text = str(request.query.get("text", "") or "").strip()
        except Exception:
            text = ""
        if not text:
            try:
                payload = await request.json(default={})
                text = str(payload.get("text") or "").strip()
            except Exception:
                text = ""
        if not text:
            return error_response("缺少 text 参数", status_code=400)
        try:
            block = await self.memory_recall(text, "", "", "", readonly=True)
        except Exception as e:
            return error_response(f"召回失败：{e!r}", status_code=500)
        dbg = getattr(self, "_last_recall_debug", {}) or {}
        return json_response({"ok": True, "block": block or "",
                              "gate": dbg.get("gate"), "engine": dbg.get("engine"),
                              "candidates": (dbg.get("candidates") or [])[:10]})

    # 面板常用开关白名单（与 status.json 的 common_cfg 一致）
    _COMMON_CFG_KEYS = ("chatin_enable", "chatin_relevance_enable",
                        "memory_recall_always", "memory_embedding_enable",
                        "notify_enable", "webui_write_enable", "reply_delay_enable",
                        "antitemplate_enable", "memory_time_range_enable",
                        "diary_handoff_enable", "memory_auto_archive_enable",
                        "entity_llm_enable")

    async def _web_fact_set_cfg(self):
        """面板常用开关直连：只允许白名单内的布尔配置，走与 /cf_set 相同的校验。"""
        if not self._webui_write_allowed(getattr(request, "username", "")):
            return error_response("无权限或面板直连写未开启", status_code=403)
        try:
            payload = await request.json(default={})
            key = str(payload.get("key") or "").strip()
            val = payload.get("value")
        except Exception:
            return error_response("缺少 key/value", status_code=400)
        if key not in self._COMMON_CFG_KEYS:
            return error_response("不在常用开关白名单内", status_code=400)
        raw = "on" if val in (True, "true", "on", 1, "1") else "off"
        new, err = self._parse_set_value(key, raw)
        if err:
            return error_response(err, status_code=400)
        if await self._apply_cfg(key, new):
            self.cfg[key] = new
            self._write_status_file()
            return json_response({"ok": True, "key": key, "value": new})
        return error_response("写入失败", status_code=500)

    def _register_web_apis(self):
        """注册面板直连写端点；框架不支持或导入失败时静默跳过。"""
        if not PANEL_WRITE_ENABLED:
            logger.info("[memgrow] 面板直连写入口已隐藏（只读面板）；代码保留")
            return
        try:
            if not hasattr(self.context, "register_web_api"):
                return
            if json_response is None or error_response is None:
                return
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/facts/delete", self._web_fact_delete,
                ["POST"], "删除一条记忆")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/facts/archive", self._web_fact_archive,
                ["POST"], "归档一条记忆")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/facts/downrank", self._web_fact_downrank,
                ["POST"], "给一条记忆降权")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/facts/edit", self._web_fact_edit,
                ["POST"], "编辑一条记忆文本")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/facts/recall_test", self._web_fact_recall_test,
                ["GET", "POST"], "召回调试（只读）")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/facts/set_cfg", self._web_fact_set_cfg,
                ["POST"], "常用开关直连")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/reviews/approve",
                self._web_review_approve, ["POST"], "应用一条待审建议")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/reviews/reject",
                self._web_review_reject, ["POST"], "忽略一条待审建议")
            self.context.register_web_api(
                "/astrbot_plugin_memgrow/reviews/batch",
                self._web_review_batch, ["POST"], "批量通过/忽略待审建议")
            logger.info("[memgrow] 面板直连写端点已注册（webui_write_enable 控制开关）")
        except Exception as e:
            _err.hit("register_web_apis", e, warn=True)


    def _export_facts(self) -> str:
        """把全部事实导出成 JSONL 文件，返回文件路径（迁移/审阅用）。"""
        out = os.path.join(P.data, "facts_export.jsonl")
        tmp = f"{out}.{time.time_ns()}.tmp"
        n = 0
        # 全库导出（不含已归档）：内存窗口开启时 self.facts 只有热数据
        rows = self.store.facts(False) if self.store else list(self.facts)
        with open(tmp, "w", encoding="utf-8") as fh:
            for f in rows:
                rec = {
                    "id": f.get("id"), "text": f.get("text"),
                    "kind": f.get("kind"), "scope": f.get("scope"),
                    "uid": f.get("uid"), "umo": f.get("umo"),
                    "w": f.get("w"), "hits": f.get("hits"),
                    "pinned": f.get("pinned"), "stale": f.get("stale"),
                    "ts": f.get("ts"), "last_hit": f.get("last_hit"),
                    "short": f.get("short"), "valid_until": f.get("valid_until"),
                    "sensitive": f.get("sensitive"), "event_day": f.get("event_day"),
                    "archived": f.get("archived"),
                }
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                n += 1
        os.replace(tmp, out)
        logger.info(f"[memgrow] 已导出 {n} 条事实到 {out}")
        return out


    async def _cmd_memory_export(self, event: AstrMessageEvent, arg: str = ""):
        """导出全部事实为 JSONL 文件（含私密标记，注意保管）。"""
        if not self._cmd_allowed(event, "memory_export"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        try:
            path = self._export_facts()
            n = self.store.count_facts(False) if self.store else len(self.facts)
            # 先发文字再发文件：平台不支持文件消息时至少还有反馈和路径
            yield event.plain_result(f"已导出 {n} 条事实（含私密标记，注意保管）：{path}")
            if Comp is not None and hasattr(Comp, "File"):
                try:
                    yield event.chain_result(
                        [Comp.File(file=path, name="facts_export.jsonl")])
                except Exception as e:
                    yield event.plain_result(f"文件发送失败（{e!r}），请去数据目录自取。")
        except Exception as e:
            yield event.plain_result(f"导出失败：{e!r}")


    async def _cmd_cf_bot_ignore(self, event: AstrMessageEvent, arg: str = ""):
        """维护 bot_ignore_ids：/cf_bot_ignore 12345 添加；del 12345 移除；list 查看。"""
        if not self._cmd_allowed(event, "cf_bot_ignore"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        ids = self._bot_ignores()
        a = (arg or "").strip()
        if not a or a.lower() == "list":
            yield event.plain_result(
                "已忽略的 bot 号：" + (", ".join(sorted(ids)) if ids else "（空）")
                + "\n用法：/cf_bot_ignore 12345,67890 添加｜del 12345 移除")
            return
        parts = a.split()
        if parts[0].lower() == "del" and len(parts) > 1:
            removed = [x for x in parts[1:] if x.isdigit() and x in ids]
            ids -= set(removed)
            yield event.plain_result(
                f"已移除 {len(removed)} 个：" + ", ".join(removed) if removed
                else "这些号不在忽略列表里。")
        else:
            added = [x.strip() for x in a.replace("，", ",").split(",")
                     if x.strip().isdigit() and x.strip() not in ids]
            ids |= set(added)
            yield event.plain_result(
                f"已添加 {len(added)} 个：" + ", ".join(added) if added
                else "没有可添加的新号（只接受纯数字）。")
        new_val = ",".join(sorted(ids))
        await self._apply_cfg("bot_ignore_ids", new_val)
        self.cfg["bot_ignore_ids"] = new_val


    async def _cmd_chatin_why(self, event: AstrMessageEvent, arg: str = ""):
        """调试：看一条群消息的相关度打分与接话决策（只读，不触发）。"""
        if not self._cmd_allowed(event, "chatin_why"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        text = (arg or "").strip()
        if not text:
            yield event.plain_result("用法：/chatin_why 一句话（模拟群消息，看相关度与决策）")
            return
        gid = self._group_id(event) or "?"
        umo = getattr(event, "unified_msg_origin", "") or ""
        rel, parts = self._relevance_score(gid, text, umo)
        thr = int(self.cfg.get("chatin_relevance_threshold", 50) or 0)
        enabled = bool(self.cfg.get("chatin_relevance_enable", False))
        lines = [f"测试句：{text[:40]}", f"相关度闸门：{'开' if enabled else '关'}｜阈值 {thr}"]
        if not parts:
            lines.append("相关度得分：0（无话题重合/关键词/问句）")
        else:
            detail = "；".join(f"{k}:{v}" if not isinstance(v, bool) else k
                               for k, v in parts.items())
            lines.append(f"相关度得分：{rel}（{detail}）")
        verdict = "不接（低于阈值，静默）" if enabled and rel < thr \
            else ("会接（过了相关度这一关，再看接话评分/概率）" if enabled else "闸门关闭，按老评分走")
        lines.append(f"决策：{verdict}")
        if enabled and bool(self.cfg.get("chatin_relevance_judge", False)):
            rec = getattr(self, "_rel_cache", {}).get(umo)
            lines.append("灰区判读：开｜"
                         + (f"最近判读相关度 {float(rec.get('related') or 0):.1f}"
                            if rec else "暂无判读缓存（灰区默认沉默，判读后同话题可放行）"))
        yield event.plain_result("\n".join(lines))


    def _archive_facts(self, kw: str = "", fid: int = 0, archive: bool = True) -> int:
        """按关键词或编号归档/取消归档，返回改动条数。"""
        if getattr(self, "_restoring", False):
            return 0
        if not archive and self.store:
            # 归档事实不在内存里，直接改库再重载
            n = self.store.unarchive_facts(kw=kw, fid=fid)
            if n:
                self._reload_facts()
                self._schedule_status_write()
            return n

        n = 0
        # 关键词走“内存 + 冷数据”；按 id 时优先内存，找不到再查库
        targets = (self._facts_matching(kw) if kw else list(self.facts))
        if fid and not any(int(x.get("id") or 0) == int(fid) for x in targets):
            f0 = self.store.fact(fid) if self.store else None
            if f0:
                targets = list(targets) + [f0]
        for f in targets:   # 循环内会 remove，targets 本身是新列表
            hit = (fid and int(f.get("id") or 0) == int(fid)) \
                or (kw and kw in str(f.get("text") or ""))
            if not hit:
                continue
            if bool(f.get("archived")) == archive:
                continue
            f["archived"] = 1 if archive else 0
            n += 1
            if self.store and f.get("id"):
                try:
                    self.store.update_fact(f["id"], archived=f["archived"])
                except Exception as e:
                    _err.hit("_archive_facts", e, warn=True)
                if archive:
                    # 归档后立即移出内存与索引（大库省内存）
                    if f in self.facts:
                        try:
                            self.facts.remove(f)
                        except ValueError:
                            pass
                    self._index_remove(f)
        if n:
            self._schedule_status_write()
        return n


    async def _cmd_memory_archive(self, event: AstrMessageEvent, arg: str = ""):
        """归档记忆（移出热召回，不删除）：/memory_archive 关键词|编号；无参数列出已归档。"""
        if not self._cmd_allowed(event, "memory_archive"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        a = (arg or "").strip()
        archived = (self.store.archived_facts(10) if self.store else [])
        if not a:
            if not archived:
                yield event.plain_result("没有归档记忆。用法：/memory_archive 关键词|编号")
            else:
                lines = ["已归档（/memory_unarchive 关键词|编号 恢复）："]
                for f in archived:
                    lines.append(f"- #{f.get('id')} {str(f.get('text') or '')[:40]}")
                yield event.plain_result("\n".join(lines))
            return
        if a.isdigit():
            n = self._archive_facts(fid=int(a))
            yield event.plain_result(f"已归档记忆 #{a}。" if n else f"没找到 #{a}（或已在归档）。")
        else:
            n = self._archive_facts(kw=a)
            yield event.plain_result(f"已归档 {n} 条包含「{a}」的记忆。" if n
                                     else "没有匹配的记忆（或已在归档）。")


    async def _cmd_memory_unarchive(self, event: AstrMessageEvent, arg: str = ""):
        """取消归档：/memory_unarchive 关键词|编号。"""
        if not self._cmd_allowed(event, "memory_unarchive"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        a = (arg or "").strip()
        if not a:
            yield event.plain_result("用法：/memory_unarchive 关键词|编号（/memory_archive 看列表）")
            return
        if a.isdigit():
            n = self._archive_facts(fid=int(a), archive=False)
            if n and self.store:
                self._reload_facts()
            yield event.plain_result(f"已恢复记忆 #{a}。" if n else f"没找到 #{a}（或未归档）。")
        else:
            n = self._archive_facts(kw=a, archive=False)
            yield event.plain_result(f"已恢复 {n} 条包含「{a}」的记忆。" if n
                                     else "没有匹配的记忆（或未归档）。")


    async def _cmd_memory_downrank(self, event: AstrMessageEvent, fid: int = 0):
        """给一条记忆降权（×0.5，下限 0.2）：面板里复制过来的命令。"""
        if not self._cmd_allowed(event, "memory_downrank"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        if not fid:
            yield event.plain_result("用法：/memory_downrank 编号（面板「记忆」页签可复制）")
            return
        new_w = self._do_fact_downrank(fid)
        if new_w is None:
            yield event.plain_result(f"没找到 #{fid}。")
            return
        yield event.plain_result(f"已把 #{fid} 降权到 {new_w:.2f}。")


    def _memory_links_text(self, kw: str, limit: int = 10) -> str:
        """共现图谱查询：找与关键词命中的事实一起被召回过的其它事实。"""
        if not kw or not self.store:
            return ""
        ids = [int(f["id"]) for f in self._facts_matching(kw, 20)
               if f.get("id") and kw in str(f.get("text") or "")][:10]
        if not ids:
            return ""
        by_id = {int(f["id"]): f for f in self.facts}
        lines = []
        seen = set()
        for r in self.store.links_of(ids, limit=limit * 2):
            oid = r["other"]
            if oid in seen:
                continue
            seen.add(oid)
            f = by_id.get(oid) or self._fact_lookup(oid)
            if not f or f.get("stale") or f.get("archived") or f.get("sensitive"):
                continue
            # 关键词命中多条时，命中的事实互相印证也算结果
            lines.append(f"- [{f.get('scope') or '全局'}] "
                         f"{str(f.get('short') or f.get('text') or '')[:40]}"
                         f"（共现 {r['w']:.0f}）")
            if len(lines) >= limit:
                break
        if not lines:
            # 冷启动兜底：共现边还少时，至少列出直接命中的事实，不空手
            matched = [by_id[i] for i in ids if i in by_id]
            matched.sort(key=lambda x: self._fact_w(x), reverse=True)
            for f in matched[:5]:
                if f.get("stale") or f.get("archived") or f.get("sensitive"):
                    continue
                lines.append(f"- [{f.get('scope') or '全局'}] "
                             f"{str(f.get('short') or f.get('text') or '')[:40]}"
                             f"（直接命中，暂无共现数据）")
        return "\n".join(lines)


    async def _cmd_memory_links(self, event: AstrMessageEvent, keyword: str = ""):
        """共现图谱：/memory_links 关键词 → 与它一起被召回过的相关记忆（关系召回）。"""
        if not self._cmd_allowed(event, "memory_links"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        kw = (keyword or "").strip()
        if not kw:
            yield event.plain_result("用法：/memory_links 关键词（如 /memory_links 咖啡）")
            return
        out = self._memory_links_text(kw)
        yield event.plain_result(out or f"「{kw}」没有相关事实，或共现边还太少（多聊几天再试）。")

    async def _cmd_memory_rollback(self, event: AstrMessageEvent, day: str = ""):
        """把事实库回滚到某天快照：/memory_rollback 列出；/memory_rollback 日期 恢复。"""
        if not self._cmd_allowed(event, "memory_rollback"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        if not self.store:
            yield event.plain_result("数据库未启用，无法回滚。")
            return
        if getattr(self, "_restoring", False):
            yield event.plain_result("正在恢复/导入/回滚中，完成后再试。")
            return
        day = (day or "").strip()
        snaps = [s for s in self.store.list_snapshots(30)
                 if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s.get("day") or "")
                 or (s.get("day") or "").startswith("rollback-")]
        if not day:
            if not snaps:
                yield event.plain_result("还没有快照（每日维护自动存，"
                                        "配置 memory_snapshots_enable 控制）。")
            else:
                lines = ["可用快照（/memory_rollback 日期 恢复；rollback-* 是回滚前的自动存档，"
                         "可用来撤销上一次回滚）："]
                for s in snaps[:12]:
                    t = datetime.fromtimestamp(float(s.get("ts") or 0), self._tz())
                    lines.append(f"- {s['day']}（{t.strftime('%m-%d %H:%M')}，{s.get('n')} 条）")
                yield event.plain_result("\n".join(lines))
            return
        if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", day)
                or re.fullmatch(r"rollback-\d+", day)):
            yield event.plain_result("日期格式：YYYY-MM-DD，或 rollback-时间戳（/memory_rollback 看可用列表）")
            return
        rows = self.store.get_snapshot(day)
        if rows is None:
            yield event.plain_result(f"没有 {day} 的快照。")
            return
        # 先给当前打紧急快照，回滚可撤销；用全库而不是内存窗口里的热数据，
        # 否则回滚后窗口外事实会被 replace_facts 的整库替换永久删除
        self.store.save_snapshot(f"rollback-{time.time_ns()}",
                                 self.store.facts(False))
        self._restoring = True
        try:
            n = self.store.replace_facts(rows)
        except Exception as e:
            self._restoring = False
            yield event.plain_result(f"回滚失败，库未改动：{e!r}")
            return
        finally:
            self._restoring = False
        self._reload_facts()
        self._log_event(f"记忆回滚到 {day}（{n} 条）")
        self._schedule_status_write()
        yield event.plain_result(
            f"已回滚到 {day} 的快照（{n} 条事实）。\n"
            "回滚前状态存在 rollback-* 快照里，可用 /memory_rollback rollback-时间戳 撤销；"
            "向量已清空，会在后台逐步重算。")


    async def _cmd_cf_restore(self, event: AstrMessageEvent, arg: str = ""):
        """从备份 zip 恢复数据库：/cf_restore <备份文件名或日期>；/cf_restore list 列出。"""
        if not self._cmd_allowed(event, "cf_restore"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        if not self.store:
            yield event.plain_result("数据库未启用，无法恢复。")
            return
        if getattr(self, "_restoring", False):
            yield event.plain_result("正在恢复/导入/回滚中，完成后再试。")
            return
        bdir = (str(self.cfg.get("backup_path") or "").strip()
                or os.path.join(P.data, "backups"))
        a = (arg or "").strip().lower()
        files = sorted((f for f in os.listdir(bdir)
                        if f.endswith((".zip", ".enc"))
                        and (f.startswith("memgrow_")
                             or f.startswith("cache_first_"))),
                       reverse=True)
        if a in ("dry-run", "dryrun", "dry", "预演", "试运行"):
            lines = ["== 恢复预演（不会改动任何东西）=="]
            if not files:
                lines.append(f"{bdir} 下没有备份")
            for f in files[:8]:
                n = self._backup_fact_count(os.path.join(bdir, f))
                lines.append(f"- {f}：{'读取失败' if n < 0 else f'{n} 条事实'}")
            lines.append("正式执行：/cf_restore <文件名>（会先自动备份当前状态）")
            yield event.plain_result("\n".join(lines))
            return
        if a in ("list", "ls", ""):
            if not files:
                yield event.plain_result(f"{bdir} 下没有备份。")
            else:
                lines = ["可用备份（/cf_restore 文件名 恢复；🔒=加密）："]
                for f in files[:12]:
                    lines.append(("- 🔒 " if f.endswith(".enc") else "- ") + f)
                yield event.plain_result("\n".join(lines))
            return
        target = None
        if a.endswith((".zip", ".enc")):
            target = a if a in files else None
        else:
            target = next((f for f in files if a in f), None)
        if target is None:
            yield event.plain_result("没找到这个备份（/cf_restore list 看列表）。")
            return
        path = os.path.join(bdir, target)
        tmp_dec = None
        if target.endswith(".enc"):
            password = str(self.cfg.get("backup_password") or "").strip()
            if not password:
                yield event.plain_result("这份备份已加密：先 /cf_set backup_password 密码（与备份时一致）再恢复。")
                return
            tmp_dec = os.path.join(P.data, f".memgrow-restore-{time.time_ns()}.zip")
            if not await asyncio.to_thread(backup_crypto.decrypt_file,
                                           path, tmp_dec, password):
                yield event.plain_result("解密失败：密码不对，或文件已损坏。")
                return
            path = tmp_dec
        try:
            # 先把目标备份里的 memory.db 抽到临时文件：
            # 稍后的自动备份若落在同一分钟，会覆盖同名 zip，不能等备份完再读
            with zipfile.ZipFile(path) as z:
                if "memory.db" not in z.namelist():
                    yield event.plain_result("这份备份里没有 memory.db，无法恢复。")
                    return
                tmp_db = os.path.join(P.data, f".restore-{time.time_ns()}.db")
                with z.open("memory.db") as src, open(tmp_db, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 256)
                        if not chunk:
                            break
                        dst.write(chunk)
            # 恢复前先备份当前状态，防止恢复错文件；备份失败就不动库
            pre, _ps, _pk = await self.backup_now()
            if not pre:
                yield event.plain_result(
                    "恢复前自动备份失败（磁盘不足/目录不可写/加密失败），已中止。\n"
                    "请先 /cf_backup 成功，或检查 backup_path 后再试。")
                return
            self._restoring = True   # 恢复期间挡住并发写，避免整库替换被污染
            try:
                expected = -1
                try:
                    _c = sqlite3.connect(tmp_db)
                    _row = _c.execute("SELECT count(*) FROM facts").fetchone()
                    expected = int(_row[0]) if _row else 0
                    _c.close()
                except Exception:
                    expected = -1
                n = await asyncio.to_thread(self.store.restore_from_db, tmp_db)
                self._reload_all()
                self._db_stats_cache = (0.0, {})
                self._log_event(f"从备份 {target} 恢复（{n} 条事实）")
                self._schedule_status_write()
                warn = ""
                if expected >= 0 and int(n) != expected:
                    warn = (f"\n⚠ 完整性校验：备份里有 {expected} 条，实际恢复 {n} 条"
                            "（可能有表缺失，建议换一份备份再试）")
                yield event.plain_result(
                    f"已从 {target} 替换 memory.db（{n} 条事实）。\n"
                    f"恢复前的状态已备份到 {os.path.basename(pre)}；"
                    "向量已清空待重算。\n"
                    "本次只替换 DB：state.json、日记 md 未动；"
                    "要连状态/日记一起恢复，用 /cf_import。" + warn)
            finally:
                self._restoring = False
        except Exception as e:
            yield event.plain_result(f"恢复失败：{e!r}")
        finally:
            try:
                if "tmp_db" in locals() and os.path.exists(tmp_db):
                    os.remove(tmp_db)
            except Exception:
                pass
            try:
                if tmp_dec and os.path.exists(tmp_dec):
                    os.remove(tmp_dec)
            except Exception:
                pass

    # ---- 备份预检（dry-run 用）----
    def _backup_fact_count(self, path: str) -> int:
        """读备份里的事实条数（不改当前库）；读不到返回 -1。"""
        tmp = None
        try:
            if path.endswith(".enc"):
                pwd = str(self.cfg.get("backup_password") or "").strip()
                if not pwd:
                    return -1
                tmp = path + f".{time.time_ns()}.zip"
                if not backup_crypto.decrypt_file(path, tmp, pwd):
                    return -1
                path = tmp
            if not zipfile.is_zipfile(path):
                return -1
            with tempfile.TemporaryDirectory() as td:
                with zipfile.ZipFile(path) as z:
                    if "memory.db" not in z.namelist():
                        return -1
                    z.extract("memory.db", td)
                conn = sqlite3.connect(os.path.join(td, "memory.db"))
                try:
                    row = conn.execute("SELECT count(*) FROM facts").fetchone()
                    return int(row[0]) if row else 0
                finally:
                    conn.close()
        except Exception as e:
            _err.hit("backup_fact_count", e, warn=False)
            return -1
        finally:
            try:
                if tmp and os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def _repair_plan(self) -> str:
        """预演修复：只报告将做什么、备份是否可用，不改动任何东西。"""
        db = os.path.join(P.data, "memory.db")
        lines = ["== 修复预演（不会改动任何东西）=="]
        if os.path.exists(db):
            lines.append(f"当前库：{db}（{os.path.getsize(db)} 字节）")
        else:
            lines.append(f"当前库：{db}（不存在）")
        lines.append("插件状态：" + ("数据库可用" if self.store else "数据库不可用（内存模式）"))
        bdir = (str(self.cfg.get("backup_path") or "").strip()
                or os.path.join(P.data, "backups"))
        try:
            files = sorted((f for f in os.listdir(bdir)
                            if (f.endswith(".zip") or f.endswith(".enc"))
                            and (f.startswith("memgrow_")
                                 or f.startswith("cache_first_"))),
                           reverse=True)
        except Exception:
            files = []
        if not files:
            lines.append("备份：目录里没有可用备份")
        for f in files[:5]:
            n = self._backup_fact_count(os.path.join(bdir, f))
            lines.append(f"- {f}（{'读取失败' if n < 0 else f'{n} 条事实'}）")
        lines.append("正式执行：/cf_repair（重建库并从上面最新可用备份恢复）")
        return "\n".join(lines)

    # ---- 一键自愈 ----
    def _repair_sync(self):
        """同步修复：保证 _restoring 在成功/失败后都会复位（否则会永久挡住写库）。"""
        self._restoring = True
        try:
            return self._repair_sync_inner()
        finally:
            self._restoring = False

    def _repair_sync_inner(self):
        """实际修复流程：关旧库 → 坏库改名 → 建新库 → 从最新可用备份恢复。

        返回 (恢复事实数, 说明文本)。供 /cf_repair 调用（在后台线程跑）。
        """
        data_dir = P.data
        os.makedirs(data_dir, exist_ok=True)
        db = os.path.join(data_dir, "memory.db")
        ts = int(time.time())
        moved = ""
        # 1) 关闭现有连接
        try:
            if self.store:
                self.store.conn.close()
        except Exception:
            pass
        self.store = None
        # 2) 坏库改名保留（不删，留证据）
        if os.path.exists(db):
            moved = os.path.join(data_dir, f"memory.db.broken.{ts}")
            try:
                os.replace(db, moved)
            except Exception:
                moved = ""
        for suf in ("-wal", "-shm"):
            try:
                p = db + suf
                if os.path.exists(p):
                    os.remove(p)
            except Exception:
                pass
        # 3) 建新库
        self.store = Store(db)
        # 4) 找最新可用备份并恢复
        bdir = (str(self.cfg.get("backup_path") or "").strip()
                or os.path.join(data_dir, "backups"))
        restored, bname = 0, ""
        try:
            files = sorted((f for f in os.listdir(bdir)
                            if (f.endswith(".zip") or f.endswith(".enc"))
                            and (f.startswith("memgrow_")
                                 or f.startswith("cache_first_"))),
                           reverse=True)
        except Exception:
            files = []
        pwd = str(self.cfg.get("backup_password") or "").strip()
        for f in files:
            path = os.path.join(bdir, f)
            tmp = None
            try:
                if f.endswith(".enc"):
                    if not pwd:
                        continue
                    tmp = os.path.join(data_dir, f".repair-{ts}.zip")
                    if not backup_crypto.decrypt_file(path, tmp, pwd):
                        continue
                    path = tmp
                if not zipfile.is_zipfile(path):
                    continue
                n = self.store.restore_from_backup(path)
                restored, bname = int(n or 0), f
                exp = self._backup_fact_count(path)
                if exp >= 0 and restored != exp:
                    _err.hit("repair_partial", None, warn=True)
                break
            except Exception as e:
                _err.hit("repair_restore", e, warn=True)
                continue
            finally:
                try:
                    if tmp and os.path.exists(tmp):
                        os.remove(tmp)
                except Exception:
                    pass
        if restored:
            note = (f"修复完成：新库已建，并从备份「{bname}」恢复 {restored} 条事实。")
        else:
            note = ("修复完成：新库已建，但没有找到可用备份（或备份都不可读），"
                    "当前是空库。")
        if moved:
            note += f"\n旧库已改名保留：{os.path.basename(moved)}"
        note += "\n建议发 /cf_check 复验，并 /cf_backup 备份一次新库。"
        return restored, note

    async def _cmd_cf_repair(self, event: AstrMessageEvent, arg: str = ""):
        """一键自愈：数据库打不开时重建，并从最近可用备份恢复。"""
        if not self._cmd_allowed(event, "cf_repair"):
            yield event.plain_result(self._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。"))
            return
        mode = (arg or "").strip().lower()
        if mode in ("dry-run", "dryrun", "dry", "预演", "试运行"):
            yield event.plain_result(await asyncio.to_thread(self._repair_plan))
            return
        if getattr(self, "_restoring", False):
            yield event.plain_result("正在恢复/导入/回滚中，完成后再试。")
            return
        if self.store is not None and mode != "force":
            yield event.plain_result(
                "数据库当前可用，无需修复。\n"
                "要强制重建（会先改名保留当前库，并从最新备份恢复）请发 /cf_repair force。")
            return
        yield event.plain_result("开始修复：重建数据库并从最新可用备份恢复…")
        try:
            _n, note = await asyncio.to_thread(self._repair_sync)
        except Exception as e:
            yield event.plain_result(f"修复失败：{e!r}\n旧库已改名保留，可把这条报错发我。")
            return
        if self.store:
            try:
                self._reload_all()
                self._db_stats_cache = (0.0, {})
            except Exception as e:
                _err.hit("repair_refresh", e, warn=True)
        self._schedule_status_write()
        self._log_event("执行了一键自愈 /cf_repair")
        yield event.plain_result(note)

    # ---- 交互式配置向导 ----
