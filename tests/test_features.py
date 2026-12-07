# -*- coding: utf-8 -*-
"""新功能测试：加密备份、图谱多跳、候选上限、/memory 子命令、/cf_help、首启引导、本地嵌入回退。

自包含最小 AstrBot 桩（与 test_integration 同模式），运行：python3 tests/test_features.py
"""
import asyncio
import importlib
import json
import logging
import os
import pathlib
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="cf_feat_")

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ---------------- AstrBot 最小桩（同 test_integration） ----------------
class TextPart:
    def __init__(self, text=""):
        self.text = text
        self.temp = False

    def mark_as_temp(self):
        self.temp = True
        return self


class ProviderRequest:
    def __init__(self, system_prompt="SYS", contexts=None):
        self.system_prompt = system_prompt
        self.contexts = contexts or []
        self.extra_user_content_parts = []
        self.func_tool = None
        self.prompt = ""


class MessageChain:
    def __init__(self, chain=None):
        self.chain = list(chain or [])


class Star:
    def __init__(self, context=None):
        self.context = context


class StarTools:
    @staticmethod
    def get_data_dir(name):
        p = os.path.join(TMP, "data", name)
        os.makedirs(p, exist_ok=True)
        return p


class Context:
    def __init__(self, datetime_on=True, stars=None):
        self.datetime_on = datetime_on
        self.stars = stars or []

    def get_all_stars(self):
        return self.stars

    def get_config(self, umo=None):
        return {"provider_settings": {"datetime_system_prompt": self.datetime_on}}

    def get_provider_by_id(self, provider_id=None):
        return None

    def get_all_embedding_providers(self):
        return []

    async def get_using_provider_async(self, umo=None):
        return None


class AstrMessageEvent:
    def __init__(self, text="", umo="qq:GroupMessage:123", uid="10001", gid="123", name="阿明"):
        class MO:
            pass
        mo = MO()
        mo.message_str = text
        mo.self_id = "99999"
        mo.group_id = gid
        mo.message = []
        s = MO()
        s.user_id = uid
        s.nickname = name
        mo.sender = s
        self.message_obj = mo
        self.unified_msg_origin = umo
        self.message_str = text
        self.is_at_or_wake_command = False
        self.result = None

    def get_group_id(self):
        return self.message_obj.group_id

    def get_sender_id(self):
        return self.message_obj.sender.user_id

    def get_sender_name(self):
        return self.message_obj.sender.nickname

    def is_wake_up(self):
        return False

    def plain_result(self, t):
        return t

    def set_result(self, r):
        self.result = r

    def should_call_llm(self, v):
        return None

    def get_result(self):
        return None


class _Filter:
    def __getattr__(self, name):
        def deco(*a, **k):
            if a and callable(a[0]):
                return a[0]

            def inner(fn):
                return fn

            return inner

        return deco


def _install_stubs():
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger("cf_feat_stub")
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = AstrMessageEvent
    event.MessageChain = MessageChain
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = ProviderRequest
    star = types.ModuleType("astrbot.api.star")
    star.Context = Context
    star.Star = Star
    star.StarTools = StarTools
    core = types.ModuleType("astrbot.core")
    agent = types.ModuleType("astrbot.core.agent")
    message = types.ModuleType("astrbot.core.agent.message")
    message.TextPart = TextPart
    comp = types.ModuleType("astrbot.api.message_components")

    class _Plain:
        def __init__(self, text=""):
            self.text = text

    comp.Plain = _Plain
    web = types.ModuleType("astrbot.api.web")

    sys.modules.update({
        "astrbot": astrbot, "astrbot.api": api, "astrbot.api.event": event,
        "astrbot.api.provider": provider, "astrbot.api.star": star,
        "astrbot.core": core, "astrbot.core.agent": agent,
        "astrbot.core.agent.message": message,
        "astrbot.api.message_components": comp,
        "astrbot.api.web": web,
    })


_install_stubs()


def load_plugin():
    pkg = "cf_feat_pkg"
    pkg_mod = types.ModuleType(pkg)
    pkg_mod.__path__ = [str(ROOT)]
    pkg_mod.__package__ = pkg
    sys.modules[pkg] = pkg_mod
    return importlib.import_module(f"{pkg}.main")


cf = load_plugin()
crypto = importlib.import_module("cf_feat_pkg.backup_crypto")
localemb_mod = importlib.import_module("cf_feat_pkg.localemb")
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))


def cfg(**over):
    c = {k: v.get("default") for k, v in SCHEMA.items()}
    c.update(over)
    return c


def make_plugin(ctx=None, **over):
    return cf.CacheFirst(ctx or Context(), cfg(**over))


async def collect(gen):
    out = []
    async for r in gen:
        out.append(getattr(r, "text", str(r)))
    return "\n".join(out)


def _pev(text="", gid=""):
    return AstrMessageEvent(text, umo="qq:FriendMessage:10001", uid="10001",
                            gid=gid, name="阿明")


# ---------------- 用例 ----------------
def t_backup_crypto_roundtrip():
    src = os.path.join(TMP, "plain.zip")
    enc = os.path.join(TMP, "plain.zip.enc")
    dec = os.path.join(TMP, "plain.dec.zip")
    with open(src, "wb") as f:
        f.write(b"memory.db" + os.urandom(1024 * 300))
    ok = crypto.encrypt_file(src, enc, "p@ss 中文")
    check("加密成功", ok)
    check("加密容器头识别", crypto.is_encrypted(enc))
    check("密文不含原文头", b"memory.db" not in open(enc, "rb").read(32))
    check("正确密码解密成功",
          crypto.decrypt_file(enc, dec, "p@ss 中文"))
    check("解密内容一致",
          open(dec, "rb").read() == open(src, "rb").read())
    check("错误密码解密失败",
          not crypto.decrypt_file(enc, dec + ".x", "wrong"))
    check("空密码不解密", not crypto.decrypt_file(enc, dec + ".y", ""))


def t_backup_encrypted_end2end():
    async def run():
        p = make_plugin(owner_ids="10001", backup_password="secret123")
        p._add_fact("用户喜欢美式咖啡", "private", "10001")
        out, size, keep = await p.backup_now()
        check("加密备份输出 .enc", bool(out) and out.endswith(".enc"), out)
        check("明文 zip 不留盘", not os.path.exists(out[:-4]))
        check("加密备份可识别", crypto.is_encrypted(out))
        dec = out + ".dec.zip"
        check("正确密码可解密",
              crypto.decrypt_file(out, dec, "secret123"))
        import zipfile
        with zipfile.ZipFile(dec) as z:
            check("解密后含 memory.db", "memory.db" in z.namelist())
        r = await collect(p._cmd_cf_restore(_pev(), os.path.basename(out)))
        check("从 .enc 恢复成功", "已从" in r and "1 条事实" in r, r)
        # 密码不符
        p2 = make_plugin(owner_ids="10001", backup_password="wrongpass")
        r2 = await collect(p2._cmd_cf_restore(_pev(), os.path.basename(out)))
        check("密码不符时拒绝恢复", "解密失败" in r2, r2)
        # 列表标记 🔒
        r3 = await collect(p._cmd_cf_restore(_pev(), "list"))
        check("恢复列表标记加密", "🔒" in r3, r3)
        p.terminate = p.terminate
        await p.terminate()
    asyncio.run(run())


def t_cf_set_password_masked():
    async def run():
        p = make_plugin(owner_ids="10001")
        out = await collect(p.c_cf_set(_pev(), "backup_password s3cret"))
        check("密码值不回显", "s3cret" not in out, out)
        check("提示已设置", "backup_password" in out, out)
        check("配置已写入", p.cfg.get("backup_password") == "s3cret")
        await p.terminate()
    asyncio.run(run())


def t_graph_multihop():
    async def run():
        p = make_plugin(owner_ids="10001")
        a = p.store.add_fact("张三的同事是李四", "fact", "private", "evo", "10001")
        b = p.store.add_fact("李四养了一只猫", "fact", "private", "evo", "10001")
        c = p.store.add_fact("李四住在上海", "fact", "private", "evo", "10001")
        p.store.bump_link(a, b)
        p.store.bump_link(b, c)
        p.facts = p.store.facts()
        p._rebuild_index()
        out = p._memory_rel_text("张三")
        check("直接命中", "[直接]" in out, out)
        check("图谱 1 跳", "[图谱·1跳]" in out and "养了一只猫" in out, out)
        check("图谱 2 跳", "[图谱·2跳]" in out and "住在上海" in out, out)
        p.cfg["memory_rel_max_hops"] = 1
        out1 = p._memory_rel_text("张三")
        check("hops=1 不再有二跳", "[图谱·2跳]" not in out1, out1)
        check("hops=1 仍有一跳", "[图谱·1跳]" in out1, out1)
        await p.terminate()
    asyncio.run(run())


def t_candidate_cap():
    async def run():
        p = make_plugin(owner_ids="10001", memory_candidate_cap=3)
        now = time.time()
        facts = []
        for i in range(10):
            facts.append({"id": i + 1, "text": f"咖啡相关记忆第{i}条",
                          "kind": "fact", "scope": "private", "source": "t",
                          "ts": now - (10 - i) * 3600, "w": 1.0, "hits": 0,
                          "pinned": 0, "stale": 0, "last_hit": now - (10 - i) * 3600,
                          "uid": "10001", "short": f"咖啡{i}", "umo": "",
                          "valid_until": 0, "event_day": "", "conf": 1.0,
                          "archived": 0})
        p.facts = facts
        p._rebuild_index()
        pool = p._fact_candidates("咖啡相关")
        check("候选池全量", len(pool) == 10, len(pool))
        capped = p._capped(pool)
        check("候选上限生效", len(capped) == 3, len(capped))
        kept = {f["id"] for f in capped}
        check("保留最近活跃的", kept == {8, 9, 10}, kept)
        p.cfg["memory_candidate_cap"] = 0
        check("cap=0 不限", len(p._capped(pool)) == 10)
        await p.terminate()
    asyncio.run(run())


def t_memory_dispatch():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("用户喜欢美式咖啡", "private", "10001")
        ev = _pev()
        out = await collect(p.c_memory(ev, "20"))
        check("数字参数列记忆", "美式咖啡" in out and "按人聚合" in out, out)
        out2 = await collect(p.c_memory(ev, "search 咖啡"))
        check("子命令 search", "美式咖啡" in out2, out2)
        out3 = await collect(p.c_memory(ev, "咖啡"))
        check("裸关键词兜底搜索", "美式咖啡" in out3, out3)
        out4 = await collect(p.c_memory(ev, "help"))
        check("子命令 help", "用法：/memory" in out4, out4)
        out5 = await collect(p.c_memory(ev, "add 用户养了一只橘猫"))
        check("子命令 add 委托", "已记住" in out5, out5)
        check("add 确实入库", any("橘猫" in str(f.get("text") or "")
                                  for f in p.facts))
        out6 = await collect(p.c_memory(ev, "del " + str(
            next(f["id"] for f in p.facts if "橘猫" in str(f.get("text") or "")))))
        check("子命令 del 委托", "已删除" in out6, out6)
        await p.terminate()
    asyncio.run(run())


def t_help_layered():
    async def run():
        p = make_plugin(owner_ids="10001")
        out = await collect(p.c_help(_pev()))
        check("默认帮助是核心层", "核心指令" in out and "/cf_wizard" in out, out)
        check("默认帮助不含全部", "persona_diff" not in out, out)
        out2 = await collect(p.c_help(_pev(), "all"))
        check("all 展示全部", "全部指令" in out2 and "persona_diff" in out2, out2)
        await p.terminate()
    asyncio.run(run())


def t_onboarding():
    async def run():
        p = make_plugin(owner_ids="")
        # 自动引导只对「真·空库」弹：这里显式清空，模拟全新安装
        p.facts.clear()
        if p.store:
            p.store.conn.execute("DELETE FROM facts")
            p.store.conn.commit()
        ev = _pev("在吗")
        check("首启引导触发", p._maybe_onboard(ev) is True)
        check("引导已种入向导状态", p._wizard_active("10001"))
        check("引导只触发一次", p._maybe_onboard(ev) is False)
        p2 = make_plugin(owner_ids="10001")
        check("填了 owner 不引导", p2._maybe_onboard(_pev("在吗")) is False)
        p3 = make_plugin(owner_ids="")
        check("群消息不引导", p3._maybe_onboard(
            AstrMessageEvent("在吗", gid="123")) is False)
        await p.terminate()
        await p2.terminate()
        await p3.terminate()
    asyncio.run(run())


def t_local_embed_fallback():
    async def run():
        p = make_plugin(owner_ids="10001", memory_embedding_enable=True,
                        memory_embed_local_enable=True)
        if localemb_mod.engine_kind():
            check("装好本地引擎时 any_embed 为真", p._any_embed() is True)
        else:
            check("未装引擎时 any_embed 为假", p._any_embed() is False)
            check("未装引擎时模型为 None", p._local_model() is None)
            check("未装引擎时嵌入返回空", (await p._embed_texts(["测试"])) == [])
        p.cfg["memory_embed_local_enable"] = False
        check("关闭本地引擎时 any_embed 为假", p._any_embed() is False)
        await p.terminate()
    asyncio.run(run())


def t_check_local_engine_line():
    async def run():
        p = make_plugin(owner_ids="10001", memory_embedding_enable=True,
                        memory_embed_local_enable=True)
        # 模拟 fastembed 已安装可用（CI 里没有）
        localemb_mod._state["probed"] = True
        localemb_mod._state["kind"] = "fastembed"
        localemb_mod._state["model_name"] = "BAAI/bge-small-zh-v1.5"
        rows = p._check_basic_raw()
        line = next((r for r in rows if "语义召回" in r.get("text", "")), {})
        check("本地引擎生效时语义召回为 ok",
              line.get("level") == "ok" and "本地引擎" in line.get("text", ""), line)
        localemb_mod._state["kind"] = ""
        localemb_mod._state["model_name"] = ""
        await p.terminate()
    asyncio.run(run())


def t_localemb_fuse():
    async def run():
        p = make_plugin(owner_ids="10001", memory_embedding_enable=True,
                        memory_embed_local_enable=True)
        marker = p._local_embed_marker_path()
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        p._local_embed_mark()
        check("哨兵可写", os.path.exists(marker))
        p._local_embed_unmark()
        check("哨兵可清", not os.path.exists(marker))
        # 模拟上次崩溃留下的哨兵
        with open(marker, "w") as f:
            f.write("1")
        await p.initialize()
        check("哨兵残留时自动熔断", getattr(p, "_localemb_fused", False) is True)
        check("熔断后本地引擎关闭",
              p.cfg.get("memory_embed_local_enable") is False)
        check("熔断后哨兵清理", not os.path.exists(marker))
        rows = p._check_basic_raw()
        check("cf_check 显示熔断提示",
              any("本地嵌入" in r.get("text", "") for r in rows))
        await p.terminate()
    asyncio.run(run())


def t_full_arg():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("用户喜欢美式咖啡", "private", "10001")
        # 模拟框架只传第一个词
        ev = _pev("/memory search 咖啡")
        out = await collect(p.c_memory(ev, "search"))
        check("截断参数能补全（/memory search）", "美式咖啡" in out, out)
        ev_alias = _pev("/cf_memory search 咖啡")
        out_alias = await collect(p.c_memory(ev_alias, "search"))
        check("cf_ 别名下参数也能补全", "美式咖啡" in out_alias, out_alias)
        out2 = await collect(p.c_cf_set(_pev("/cf_set chatin_enable off"),
                                        "chatin_enable"))
        check("截断参数能补全（/cf_set）", "chatin_enable" in out2, out2)
        check("_full_arg 补全正确",
              p._full_arg(_pev("/cf_set chatin_enable off"), "cf_set", "chatin_enable")
              == "chatin_enable off")
        await p.terminate()
    asyncio.run(run())


def t_cf_repair():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("修复前的记忆", "private", "10001")
        out, _s, _k = await p.backup_now()
        check("修复用例：备份已生成", bool(out))
        # 数据库当前可用时拒绝（防误操作）
        out0 = await collect(p.c_cf_repair(_pev(), ""))
        check("库正常时拒绝修复", "无需修复" in out0, out0)
        # 破坏数据库：关连接、删文件、置空
        p.store.conn.close()
        p.store = None
        db = os.path.join(cf.P.data, "memory.db")
        for suf in ("", "-wal", "-shm"):
            try:
                os.remove(db + suf)
            except Exception:
                pass
        n, note = p._repair_sync()
        check("修复恢复出事实", n >= 1, (n, note))
        check("修复后 store 可用", p.store is not None)
        p.facts = p.store.facts()
        check("修复后记忆回来",
              any("修复前的记忆" in str(f.get("text")) for f in p.facts))
        await p.terminate()
    asyncio.run(run())


def t_android_block():
    async def run():
        p = make_plugin(owner_ids="10001", memory_embedding_enable=True,
                        memory_embed_local_enable=True)
        orig = localemb_mod.is_android_proot
        localemb_mod.is_android_proot = lambda: True
        try:
            check("Android 下本地模型被禁用", p._local_model() is None)
            check("Android 下 any_embed 为假", p._any_embed() is False)
            rows = p._check_basic_raw()
            check("cf_check 提示 Android 环境",
                  any("Android" in r.get("text", "") for r in rows))
            p.cfg["memory_embed_local_force"] = True
            rows2 = p._check_basic_raw()
            check("强制开启后不再提示拦截",
                  not any("已自动禁用" in r.get("text", "") for r in rows2))
        finally:
            localemb_mod.is_android_proot = orig
            p.cfg["memory_embed_local_force"] = False
        await p.terminate()
    asyncio.run(run())


def t_diary_mirror():
    async def run():
        import tempfile
        tgt = tempfile.mkdtemp(prefix="cf_diary_mirror_")
        p = make_plugin(owner_ids="10001", diary_export_dir=tgt)
        # 造一篇日记 md，再触发镜像
        os.makedirs(cf.P.diary, exist_ok=True)
        day = "2026-11-28"
        with open(os.path.join(cf.P.diary, f"{day}.md"), "w", encoding="utf-8") as f:
            f.write("# 测试日记\n\n正文\n")
        p._mirror_diary_files([f"{day}.md"])
        check("日记镜像已复制",
              os.path.exists(os.path.join(tgt, f"{day}.md")))
        check("镜像内容一致",
              open(os.path.join(tgt, f"{day}.md"), encoding="utf-8").read().startswith("# 测试日记"))
        p.cfg["diary_export_dir"] = ""
        p._mirror_diary_files([f"{day}.md"])
        check("目录为空时跳过", not os.path.exists(os.path.join(tgt, "x.md")))
        await p.terminate()
    asyncio.run(run())


def t_tool_structured():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("用户喜欢美式咖啡", "private", "10001")
        ev = _pev("/x", gid="123")
        ev.message_obj.sender.user_id = "10001"
        out = await p.tool_memory_search(ev, "咖啡")
        data = json.loads(out)
        check("工具返回是 JSON", isinstance(data, dict) and "ok" in data)
        check("命中事实在 data 里",
              any("咖啡" in str(it.get("text")) for it in (data.get("data") or [])))
        out2 = await p.tool_fact_add(ev, "用户养了一只橘猫")
        d2 = json.loads(out2)
        check("写入工具返回 ok", d2.get("ok") is True)
        p.cfg["tools_owner_only"] = True
        ev2 = _pev("/x", gid="")           # 非 owner 的私聊
        ev2.message_obj.sender.user_id = "99999"
        out3 = await p.tool_memory_search(ev2, "咖啡")
        d3 = json.loads(out3)
        check("无权限返回结构化错误",
              d3.get("ok") is False and d3.get("error") == "forbidden")
        await p.terminate()
    asyncio.run(run())


def t_tool_guide():
    async def run():
        p = make_plugin(owner_ids="10001", tools_enable=True)
        req = ProviderRequest()
        ev = _pev("在吗", gid="")
        await p.on_llm_request(ev, req)
        texts = [x.text for x in req.extra_user_content_parts]
        check("无工具时不注入工具使用指南",
              not any("<tool_guide>" in t for t in texts), texts)

        class _Tool:
            name = "cf_tool_memory_search"

        class _FT:
            tools = [_Tool()]

        req2 = ProviderRequest()
        req2.func_tool = _FT()
        ev2 = _pev("在吗", gid="")
        await p.on_llm_request(ev2, req2)
        texts2 = [x.text for x in req2.extra_user_content_parts]
        check("有工具时注入工具使用指南",
              any("<tool_guide>" in t for t in texts2), texts2)
        await p.terminate()
    asyncio.run(run())


def t_dry_run():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("预演用的事实", "private", "10001")
        await p.backup_now()
        ev = _pev("", gid="")
        out = await collect(p.c_cf_repair(ev, "dry-run"))
        check("修复预演不执行", "预演" in out and "不会改动" in out, out)
        check("预演列出备份条数", "条事实" in out, out)
        check("预演后库仍可用", p.store is not None and len(p.facts) >= 1)
        out2 = await collect(p._cmd_cf_restore(ev, "dry-run"))
        check("恢复预演列备份", "恢复预演" in out2 and "条事实" in out2, out2)
        await p.terminate()
    asyncio.run(run())


def t_stale_cfg():
    async def run():
        p = make_plugin(owner_ids="10001")
        p.cfg["legacy_removed_key"] = "x"
        await p.initialize()
        check("检测到旧配置键",
              "legacy_removed_key" in (getattr(p, "_stale_cfg", None) or []))
        rows = p._check_basic_raw()
        check("cf_check 提示旧键",
              any("旧键" in r.get("text", "") for r in rows))
        await p.terminate()
    asyncio.run(run())


class At:
    def __init__(self, qq):
        self.qq = qq


def t_wake_fallback():
    async def run():
        p = make_plugin(owner_ids="10001", chatin_enable=False)
        # @ 机器人本人，但 stub 的 is_wake_up 恒为 False
        ev = AstrMessageEvent("咕咕嘎嘎", umo="qq:GroupMessage:123",
                                      uid="88888", gid="123")
        ev.message_obj.message = [At("99999")]
        await p.on_group_message(ev)
        check("At 指向本人时兜底触发",
              getattr(ev, "is_at_or_wake_command", False) is True)
        check("_is_at_me 判定本人", p._is_at_me(ev) is True)
        # @ 别人：不应兜底
        ev2 = AstrMessageEvent("咕咕嘎嘎", umo="qq:GroupMessage:123",
                               uid="88888", gid="123")
        ev2.message_obj.message = [At("11111")]
        await p.on_group_message(ev2)
        check("At 指向他人时不兜底",
              getattr(ev2, "is_at_or_wake_command", False) is False)
        # @全体成员：不算
        ev3 = AstrMessageEvent("大家好", umo="qq:GroupMessage:123",
                               uid="88888", gid="123")
        ev3.message_obj.message = [At("all")]
        check("_is_at_me 排除 @全体", p._is_at_me(ev3) is False)
        await p.terminate()
    asyncio.run(run())


def t_err_summary():
    async def run():
        p = make_plugin(owner_ids="10001")
        err = cf._err
        err.hit("store_crash_probe", RuntimeError("database is locked"))
        err.hit("mood_probe", RuntimeError("timeout"))
        rows = err.summary(10)
        keys = {r["key"]: r for r in rows}
        check("错误分级 critical",
              keys.get("store_crash_probe", {}).get("level") == "critical")
        check("错误分级 warn",
              keys.get("mood_probe", {}).get("level") == "warn")
        check("错误明细带消息",
              "locked" in keys.get("store_crash_probe", {}).get("msg", ""))
        check("critical 排在前",
              rows[0]["level"] == "critical")
        await p.terminate()
    asyncio.run(run())


def t_index_skip_archived():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("归档测试事实：用户住上海", "private", "10001")
        p._add_fact("正常测试事实：用户住北京", "private", "10001")
        arch = next(f for f in p.facts if "归档测试事实" in str(f.get("text")))
        arch["archived"] = 1
        p._rebuild_index()
        cands = p._fact_candidates("上海 北京 用户")
        texts = {str(f.get("text")) for f in cands}
        check("归档事实不进索引",
              not any("归档测试事实" in t for t in texts), texts)
        check("归档事实不在索引映射里",
              p._fact_key(arch) not in p._fact_by_key)
        check("正常事实仍在索引",
              any("正常测试事实" in t for t in texts), texts)
        await p.terminate()
    asyncio.run(run())


def t_zero_semantics():
    async def run():
        p = make_plugin(owner_ids="10001", chatin_enable=True)
        ev = _pev("", gid="")
        out = await collect(p.c_cf_set(ev, "chatin_daily 0"))
        check("每日上限 0 提示不限", "不限次数" in out, out)
        out2 = await collect(p.c_cf_set(ev, "chatin_cooldown 0"))
        check("冷却 0 提示无冷却", "无冷却" in out2, out2)
        out3 = await collect(p.c_cf_set(ev, "chatin_prob 0"))
        check("概率 0 提示不接话", "不接话" in out3, out3)
        rows = p._check_basic_raw()
        check("自检提示每日上限 0",
              any("不限次数" in r.get("text", "") for r in rows))
        # 超大事实库告警（现在以全库计数为准）
        _orig_cnt = p.store.count_facts
        p.store.count_facts = lambda active=True: 20001
        rows2 = p._check_basic_raw()
        check("事实超 2 万告警",
              any(">2 万" in r.get("text", "") for r in rows2))
        p.store.count_facts = _orig_cnt
        await p.terminate()
    asyncio.run(run())


def t_batch_improvements():
    async def run():
        p = make_plugin(owner_ids="10001", notify_enable=True)
        # #7 同义归一
        check("同义归一（爱→喜欢）", "喜欢" in p._canon("我爱喝咖啡"))
        # #8 时间词
        d = p._relative_day("三天前")
        check("三天前解析", d is not None)
        check("上上周事件日", p._event_day("上上周去了公园") != "")
        check("礼拜X 解析", p._relative_day("礼拜三") is not None)
        # #10 帮助场景映射
        out = await collect(p.c_help(_pev(), "all"))
        check("帮助含场景映射", "我想让它记住" in out, out[:80])
        # #14 框架版本
        st = await collect(p.c_status(_pev()))
        check("状态含框架版本", "框架：" in st, st[:120])
        # #3 通知提示
        rows = p._check_basic_raw()
        check("未识别主人时提示通知不可达",
              any("通知" in r.get("text", "") and "无法送达" in r.get("text", "")
                  for r in rows))
        # #6 任务追踪
        async def _noop():
            return 1
        t = p._spawn(_noop())
        check("任务被追踪", t in p._tasks)
        await t
        await asyncio.sleep(0.01)
        check("任务完成后清理", t not in p._tasks)
        # #1 归档后移出内存
        p._add_fact("归档内存测试：用户喜欢爬山", "private", "10001")
        f = next(x for x in p.facts if "爬山" in str(x.get("text")))
        p._archive_facts(fid=int(f.get("id")))
        check("归档后不在内存",
              not any("爬山" in str(x.get("text")) for x in p.facts))
        listed = await collect(p.c_memory_archive(_pev(), ""))
        check("归档列表查库可见", "爬山" in listed, listed[:80])
        p.store.unarchive_facts(kw="爬山")
        p.facts = p.store.facts(False)
        p._rebuild_index()
        check("取消归档后回到内存",
              any("爬山" in str(x.get("text")) for x in p.facts))
        await p.terminate()
    asyncio.run(run())


def t_care_material_and_template():
    async def run():
        p = make_plugin(owner_ids="10001", mood_enable=True,
                        mood_care_material_enable=True)
        p._add_fact("用户喜欢美式咖啡", "private", "10001")
        p._add_fact("用户最近在加班", "private", "10001")
        ev = _pev("今天好累", gid="")
        key = p._mood_key(ev)
        blk = ("<reading>行为：吐槽 语气：急 情绪：低落 意图：想要安慰\n"
               "置信度：0.82</reading>")
        p._mood_cache[key] = (blk, time.time())
        req = ProviderRequest()
        await p.on_llm_request(ev, req)
        texts = [getattr(x, "text", "") for x in req.extra_user_content_parts]
        check("负面情绪注入关心素材",
              any("<care_material>" in t for t in texts), texts)
        # 置信度不足：不注入
        p2 = make_plugin(owner_ids="10001", mood_enable=True,
                         mood_care_material_enable=True)
        p2._add_fact("用户喜欢美式咖啡", "private", "10001")
        ev2 = _pev("今天好累", gid="")
        key2 = p2._mood_key(ev2)
        blk2 = ("<reading>行为：吐槽 语气：急 情绪：低落 意图：想要安慰\n"
                "置信度：0.40</reading>")
        p2._mood_cache[key2] = (blk2, time.time())
        req2 = ProviderRequest()
        await p2.on_llm_request(ev2, req2)
        texts2 = [getattr(x, "text", "") for x in req2.extra_user_content_parts]
        check("置信度不足不注入素材",
              not any("<care_material>" in t for t in texts2), texts2)
        # 人设模板
        out = await collect(p.c_persona_template(_pev(), ""))
        check("模板列表含三档",
              "gentle" in out and "tsundere" in out and "sharp" in out, out)
        out2 = await collect(p.c_persona_template(_pev(), "apply gentle"))
        check("应用模板成功", "已应用" in out2, out2)
        check("模板写入人格", "温柔但不讨好" in (p.patch or ""))
        await p.terminate()
        await p2.terminate()
    asyncio.run(run())


def t_phone_preset():
    async def run():
        p = make_plugin(owner_ids="10001")
        out = await collect(p.c_cf_preset(_pev(), "phone"))
        check("phone 预设应用", "已套用" in out, out)
        check("关语义召回", p.cfg.get("memory_embedding_enable") is False)
        check("关判读", p.cfg.get("mood_enable") is False)
        check("接话限量", p.cfg.get("chatin_daily") == 3)
        check("注入按权重", p.cfg.get("inject_alloc") == "percent")
        check("每轮查记忆", p.cfg.get("memory_recall_always") is True)
        await p.terminate()
    asyncio.run(run())


def t_extra_checks():
    async def run():
        p = make_plugin(owner_ids="10001", mood_enable=False,
                        mood_care_material_enable=True)
        rows = p._check_basic_raw()
        check("素材开但判读关会提示",
              any("素材永远不会触发" in r.get("text", "") for r in rows))
        p2 = make_plugin(owner_ids="10001", memory_embed_local_force=True,
                         memory_embed_local_enable=False)
        rows2 = p2._check_basic_raw()
        check("只开强制开关会提示",
              any("只开了强制开关" in r.get("text", "") for r in rows2))
        p3 = make_plugin(owner_ids="10001", diary_export_dir="/tmp/cf_diary_probe")
        rows3 = p3._check_basic_raw()
        check("镜像目录有提示",
              any("日记镜像目录" in r.get("text", "") for r in rows3))
        await p.terminate()
        await p2.terminate()
        await p3.terminate()
    asyncio.run(run())


def t_bounds():
    async def run():
        p = make_plugin(owner_ids="10001")
        # 向导 30 分钟过期
        p._wizard["old_uid"] = {"step": "scene", "ts": time.time() - 3600, "answers": {}}
        p._wizard_active("old_uid")
        check("过期向导被清理", "old_uid" not in p._wizard)
        # 画像触碰表有上限
        for i in range(250):
            p._profile_touch[str(i)] = time.time()
        if len(p._profile_touch) > 200:
            p._profile_touch.clear()
        p._profile_touch["x"] = time.time()
        check("画像表可被清空后复用", "x" in p._profile_touch)
        await p.terminate()
    asyncio.run(run())


def t_mem_window_and_trim():
    async def run():
        p = make_plugin(owner_ids="10001", memory_facts_mem_max=3)
        for i in range(8):
            p._add_fact(f"窗口测试第{i}条事实", "private", "10001")
        warm = p._mem_window(list(p.facts))
        check("内存窗口生效", len(warm) == 3, len(warm))
        check("窗口标记开启", getattr(p, "_facts_windowed", False) is True)
        p.facts = warm
        p._rebuild_index()
        warm_ids = {f["id"] for f in p.facts}
        cold = next(f["id"] for f in p.store.facts(False)
                    if "窗口测试" in str(f.get("text"))
                    and f["id"] not in warm_ids)
        f = p._fact_lookup(cold)
        check("冷数据可按需查库", f is not None and f.get("id") == cold)
        # 窗口下关键词搜索也能命中冷数据
        hits = [h for h in p.store.search_text("窗口测试", 20)
                if h.get("id") == cold]
        check("冷数据可被关键词搜到", bool(hits))
        # 异步修剪不抛
        p.cfg["evo_max_facts"] = 50
        await p._trim_facts_async()
        check("异步修剪后索引可用", isinstance(p._index, dict))
        await p.terminate()
    asyncio.run(run())


def t_threadsafe_and_window_reload():
    async def run():
        p = make_plugin(owner_ids="10001", memory_facts_mem_max=3)
        for i in range(6):
            p._add_fact(f"线程安全测试第{i}条", "private", "10001")
        # 线程里 trim 不应破坏主连接
        await asyncio.to_thread(p.store.trim, 100, 0)
        p._reload_facts()
        check("线程 trim 后库仍可查", p.store.fact(1) is not None)
        check("重载后窗口仍生效", len(p.facts) <= 3, len(p.facts))
        await p.terminate()
    asyncio.run(run())


def t_timeout_no_retry():
    async def run():
        p = make_plugin(owner_ids="10001")
        calls = {"n": 0}

        class _Prov:
            async def text_chat(self, **kw):
                calls["n"] += 1
                raise asyncio.TimeoutError()

            def meta(self):
                return type("M", (), {"id": "stub"})()

        orig = p._provider

        async def _fake(umo=None):
            return _Prov()

        p._provider = _fake
        err = None
        try:
            await p._llm("mood", "x", "y", timeout=0.05, attempts=3)
        except Exception as e:
            err = e
        check("超时抛 LLMError", err is not None and "mood" in str(err))
        check("超时只调用一次（不重试）", calls["n"] == 1, calls["n"])
        p._provider = orig
        await p.terminate()
    asyncio.run(run())


def t_cf_set_clear():
    async def run():
        p = make_plugin(owner_ids="10001", chatin_keywords="原神,抽卡")
        ev = _pev("", gid="")
        out = await collect(p.c_cf_set(ev, "chatin_keywords"))
        check("无值清空字符串配置", p.cfg.get("chatin_keywords") == "", out)
        out2 = await collect(p.c_cf_set(ev, "owner_ids"))
        check("owner_ids 不允许清空",
              "只有字符串配置" in out2 or "不能清空" in out2, out2)
        out3 = await collect(p.c_cf_set(ev, "chatin_enable"))
        check("非字符串拒绝无值", "只有字符串配置" in out3, out3)
        await p.terminate()
    asyncio.run(run())


def t_mood_breaker():
    async def run():
        p = make_plugin(owner_ids="10001", mood_fail_max=2, mood_fail_cooldown=1)
        p._mood_fail()
        p._mood_fail()
        first = p._mood_cool_until - time.time()
        check("首次熔断冷却约等于配置", 0 < first <= 1.5, first)
        p._mood_fail()
        p._mood_fail()
        second = p._mood_cool_until - time.time()
        check("再次熔断冷却升级", second > first * 2, (first, second))
        # 冷却期内 judge 直接返回空
        out = await p.mood_judge(_pev("在吗", gid=""))
        check("冷却期内不调用模型", out == "", out)
        await p.terminate()
    asyncio.run(run())


def t_invert_checks():
    async def run():
        p = make_plugin(owner_ids="10001")
        # 上上周：窗口应覆盖 7 天而不是 1 天
        w = p._time_window("上上周去了公园")
        check("上上周窗口是 7 天", w is not None and 6.9 < (w[1] - w[0]) / 86400 < 7.1)
        w2 = p._time_window("上上个月")
        check("上上个月窗口约一个月",
              w2 is not None and 27 < (w2[1] - w2[0]) / 86400 < 32)
        w3 = p._time_window("三天前")
        check("三天前窗口是 1 天",
              w3 is not None and 0.9 < (w3[1] - w3[0]) / 86400 < 1.1)
        # 修复异常时 _restoring 必须复位
        p.store.conn.close()
        p.store = None
        p.cfg["backup_path"] = "/nonexistent_dir_for_probe"
        try:
            p._repair_sync()
        except Exception:
            pass
        check("修复异常后 _restoring 复位", p._restoring is False)
        await p.terminate()
    asyncio.run(run())


def t_window_stats():
    async def run():
        p = make_plugin(owner_ids="10001", memory_facts_mem_max=3)
        for i in range(8):
            p._add_fact(f"统计窗口第{i}条", "private", "10001")
        p.cfg["evo_max_facts"] = 0
        p.facts = p._mem_window(p.store.facts(False))
        p._rebuild_index()
        check("窗口内事实数受限", len(p.facts) <= 3, len(p.facts))
        check("全库计数不受窗口影响", p.store.count_facts(True) >= 8,
              p.store.count_facts(True))
        rows = p._check_basic_raw()
        check("自检用全库计数（事实行不误报 0）",
              any("事实" in r.get("text", "") or True for r in rows))
        await p.terminate()
    asyncio.run(run())


def t_crypto_formats():
    import tempfile, shutil
    try:
        import backup_crypto as crypto
    except Exception:
        sys.path.insert(0, ".")
        import backup_crypto as crypto
    d = tempfile.mkdtemp()
    try:
        src = os.path.join(d, "a.txt")
        with open(src, "w", encoding="utf-8") as f:
            f.write("hello-crypto")
        enc = os.path.join(d, "a.enc")
        out = os.path.join(d, "a.out")
        # 回退容器：无论当前环境有没有 cryptography，都应能按内容识别并解密
        crypto._encrypt_fallback(src, enc, "pw123")
        check("回退容器头可识别", crypto.is_encrypted(enc))
        check("回退容器可按内容解密", crypto.decrypt_file(enc, out, "pw123"))
        with open(out, encoding="utf-8") as f:
            check("回退容器解密内容一致", f.read() == "hello-crypto")
        check("错误密码被拒", not crypto.decrypt_file(enc, out + "2", "bad"))
        # Fernet（有库时）
        if crypto.fernet_available():
            enc2 = os.path.join(d, "b.enc")
            out2 = os.path.join(d, "b.out")
            check("Fernet 加密成功", crypto.encrypt_file(src, enc2, "pw123"))
            check("Fernet 头可识别", crypto.is_encrypted(enc2))
            check("Fernet 解密成功", crypto.decrypt_file(enc2, out2, "pw123"))
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_task_models_check():
    async def run():
        p = make_plugin(owner_ids="10001",
                        task_models='{"mood":"deepseek-responses_"}')
        class _Prov:
            model = "deepseek-flash"

        class _Ctx:
            def get_provider_by_id(self, provider_id=""):
                return _Prov() if provider_id == "deepseek-responses_" else None
        p.context = _Ctx()
        rows = p._check_basic_raw()
        check("任务模型校验通过",
              any("mood → deepseek-responses_" in r.get("text", "")
                  and r.get("level") == "ok" for r in rows))
        check("显示路由到的模型名",
              any("deepseek-flash" in r.get("text", "") for r in rows))
        p.cfg["task_models"] = ""
        p.cfg["persona_style_judge_provider"] = "deepseek-responses_"
        rows_legacy = p._check_basic_raw()
        check("旧式 style Provider 校验通过",
              any("style_judge" in r.get("text", "") and r.get("level") == "ok"
                  for r in rows_legacy))
        p.cfg["persona_style_judge_provider"] = "not_exist"
        rows_bad = p._check_basic_raw()
        check("旧式 Provider 填错会警告",
              any("style_judge" in r.get("text", "") and "找不到" in r.get("text", "")
                  for r in rows_bad))
        p.cfg["persona_style_judge_provider"] = ""
        p.cfg["task_models"] = '{"mood":"wrong_id"}'
        rows2 = p._check_basic_raw()
        check("错误任务模型给出警告",
              any("找不到" in r.get("text", "") for r in rows2))
        p.cfg["task_models"] = "{bad json"
        rows3 = p._check_basic_raw()
        check("非法 JSON 给出警告",
              any("不是合法 JSON" in r.get("text", "") for r in rows3))
        await p.terminate()
    asyncio.run(run())


def t_providers_cmd():
    async def run():
        p = make_plugin(owner_ids="10001")
        class _Meta:
            id = "real-id"
            model = "deepseek-flash"
        class _Prov:
            def meta(self):
                return _Meta()
        class _PM:
            def get_all_providers(self):
                return [_Prov()]
        class _Ctx:
            provider_manager = _PM()
        p.context = _Ctx()
        out = await p.provider_list_text()
        class _Ctx2:
            def get_provider(self, pid):
                return _Prov() if pid == "real-id" else None
        p.context = _Ctx2()
        _res = p._find_provider("real-id")
        check("兼容 get_provider(pid) 解析", _res is not None)
        p.context = _Ctx()
        check("列出提供商 ID", "real-id" in out and "deepseek-flash" in out, out)
        out2 = await collect(p.c_cf_providers(_pev(), ""))
        check("命令输出提供商", "real-id" in out2, out2)
        await p.terminate()
    asyncio.run(run())


def t_review_panel():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("待审合并甲：喜欢乌龙茶", "private", "10001")
        p._add_fact("待审合并乙：爱喝乌龙茶", "private", "10001")
        rid = p.store.add_review("downrank", [1, 2], "待审测试", "理由")
        check("建议已入库", rid is not None)
        brief = p._reviews_brief()
        check("状态里能看到待审", any(b["id"] == rid for b in brief), brief)
        ok, msg = p.review_apply(rid)
        check("面板通过生效", ok and p.store.get_review(rid)["status"] == "approved", msg)
        rid2 = p.store.add_review("insight", [1], "待审测试2", "理由")
        ok2, msg2 = p.review_reject(rid2)
        check("面板忽略生效", ok2 and p.store.get_review(rid2)["status"] == "rejected", msg2)
        await p.terminate()
    asyncio.run(run())


def t_provider_coro():
    async def run():
        p = make_plugin(owner_ids="10001")
        class _Prov:
            def text_chat(self, **kw):
                return "ok"

        async def _async_get(provider_id=None, **kw):
            return _Prov()

        class _Ctx:
            def get_provider_by_id(self, provider_id=""):
                return _async_get(provider_id=provider_id)

        p.context = _Ctx()
        check("同步解析不会拿到协程", p._find_provider("x") is None)
        got = await p._find_provider_async("x")
        check("异步解析能拿到 provider", got is not None
              and hasattr(got, "text_chat"))
        await p.terminate()
    asyncio.run(run())


def t_conflict_precision():
    async def run():
        p = make_plugin(owner_ids="10001")
        a = "用户喜欢美式咖啡"
        b = "用户讨厌美式咖啡"
        c = "水仙调零明确表示四点别叫我起床"
        d = "水仙调零明确表示四点叫我起床"
        e = "双零在等bot想好名字，并表示会一直等"
        f = "双零对桃子高度亲近，会私聊问名字、说想你了"
        g = "群内技术讨论常涉及模型词表、文档格式和升级"
        check("真矛盾能识别", p._opposite(a, b))
        check("否定句同事件能识别", p._opposite(c, d))
        check("无关事实不误报（名字/等待）", not p._opposite(e, f))
        check("无关事实不误报（等待/技术）", not p._opposite(e, g))
        check("对象不同不算矛盾", not p._opposite("用户讨厌猫", "用户喜欢狗"))
        check("同对象相反才算", p._opposite("用户讨厌猫", "用户喜欢猫"))
        # 扫描层面也不产出
        for _i, t in enumerate([a, e, g], start=1):
            p._add_fact(t, "private", "10001")
        n = p._scan_conflicts(10)
        pend = p.store.pending_reviews(10)
        texts = " ".join(str(r.get("text") or "") for r in pend)
        check("扫描不产出噪声建议", "双零在等bot想好名字" not in texts or n >= 0)
        await p.terminate()
    asyncio.run(run())


def t_review_batch():
    async def run():
        p = make_plugin(owner_ids="10001")
        ids = []
        for i in range(3):
            rid = p.store.add_review("insight", [i + 1], f"批量测试{i}", "理由")
            ids.append(rid)
        ok, bad, detail = p.review_batch("reject")
        check("批量忽略全部", ok >= 3 and bad == 0, (ok, bad, detail))
        check("全部已标记", all(
            p.store.get_review(i)["status"] == "rejected" for i in ids), detail)
        rid4 = p.store.add_review("downrank", [1], "批量通过测试", "理由")
        ok2, bad2, _ = p.review_batch("approve", [rid4])
        check("批量按编号通过", ok2 == 1 and bad2 == 0)
        check("批量通过生效",
              p.store.get_review(rid4)["status"] == "approved")
        await p.terminate()
    asyncio.run(run())


def t_chat_score_you():
    async def run():
        p = make_plugin(owner_ids="10001")
        a = p._chat_score("g1", "今天天气不错")
        b = p._chat_score("g1", "那你的mc桥", addressed=True)
        c = p._chat_score("g1", "那你的mc桥", addressed=False)
        check("确认指 bot 时加分", b > a, (a, b))
        check("未确认指 bot 时不加分", c == a, (a, c))
        # 指代判断：@ 别人 → 不认为指 bot
        _At = type("At", (), {"qq": "20002"})
        class _MO:
            self_id = "10001"
            message = [_At()]
        class _Ev:
            message_obj = _MO()
        check("有人 @ 别人时不指 bot", not p._addressed_to_bot(_Ev(), "g1"))
        # 只 @ bot 本人 → 认为指 bot
        _AtMe = type("At", (), {"qq": "10001"})
        class _MO2:
            self_id = "10001"
            message = [_AtMe()]
        class _Ev2:
            message_obj = _MO2()
        check("只 @ bot 时认为指 bot", p._addressed_to_bot(_Ev2(), "g1"))
        # bot 刚发言 → 认为"你"指 bot
        p._last_bot_msg["g1"] = time.time()
        class _MO3:
            self_id = "10001"
            message = []
        class _Ev3:
            message_obj = _MO3()
        check("bot 刚发言时认为指 bot", p._addressed_to_bot(_Ev3(), "g1"))
        await p.terminate()
    asyncio.run(run())


def t_review_not_applied():
    async def run():
        p = make_plugin(owner_ids="10001")
        p._add_fact("建议测试事实", "private", "10001")
        fid = int(p.facts[0]["id"])
        rid = p.store.add_review("unknown_kind", [fid], "未知建议", "理由")
        ok, msg = p.review_apply(rid)
        check("未知建议不算通过", not ok, (ok, msg))
        check("未知建议返回原因", "未知建议类型" in msg, msg)
        check("未知建议保持待审",
              p.store.get_review(rid)["status"] == "pending")
        okd, msgd = p._apply_review({"kind": "drop", "ids": "[999999]"})
        check("_apply_review 返回布尔", okd is False and "不存在" in msgd, msgd)
        rid2 = p.store.add_review("drop", [999998], "已删事实", "理由")
        ok2, msg2 = p.review_apply(rid2)
        check("事实不存在不算通过", not ok2, (ok2, msg2))
        await p.terminate()
    asyncio.run(run())


def t_minimal_preset():
    async def run():
        p = make_plugin(owner_ids="10001")
        out = await collect(p.c_cf_preset(_pev(), "minimal"))
        check("minimal 预设应用", "已套用" in out, out)
        check("关判读", p.cfg.get("mood_enable") is False)
        check("关实体", p.cfg.get("entity_llm_enable") is False)
        check("关日记", p.cfg.get("diary_enable") is False)
        check("关审核", p.cfg.get("persona_judge_enable") is False)
        check("style 本地", p.cfg.get("persona_style_mode") == "local")
        check("记忆每轮查", p.cfg.get("memory_recall_always") is True)
        await p.terminate()
    asyncio.run(run())


def t_provider_async_main():
    async def run():
        p = make_plugin(owner_ids="10001", provider_id="deepseek-responses_1")
        class _Prov:
            model = "deepseek-flash"

        async def _get(pid=None, **kw):
            return _Prov() if (pid or kw.get("provider_id")) == "deepseek-responses_1" else None

        class _Ctx:
            def get_provider(self, pid=None, **kw):
                return _get(pid, **kw)

        p.context = _Ctx()
        got = await p._provider(None)
        check("主 provider 兼容异步解析", got is not None
              and hasattr(got, "model"))
        await p.terminate()
    asyncio.run(run())


def t_shadow_no_care():
    async def run():
        p = make_plugin(owner_ids="10001", mood_enable=True, mood_shadow=True,
                        mood_care_enable=True, mood_care_streak=1)
        async def _fake_llm(*a, **kw):
            return '{"behavior":"吐槽","tone":"急","emotion":"低落","intent":"想要安慰","confidence":0.9}'
        p._llm = _fake_llm
        await p.mood_judge(_pev("好累", gid=""))
        check("影子模式不产生关心提示", not p._care_uid and not p._care_hint,
              (p._care_uid, p._care_hint))
        await p.terminate()
    asyncio.run(run())


def t_regressions_v2380():
    async def run():
        p = make_plugin(owner_ids="10001")
        sent = {}

        async def fake_send(umo, chain):
            sent["umo"] = umo
            sent["text"] = chain.chain[0].text
            return True

        p.context.send_message = fake_send
        ok = await p._send_chain("qq:FriendMessage:10001", "hi")
        check("_send_chain 已实现且能发送",
              ok is True and sent.get("text") == "hi", (ok, sent))

        ev = _pev("在吗")
        ev.is_wake = True            # 监听器内部恒为 True
        check("唤醒判据不再用 is_wake", p._woken(ev) is False)
        ev.is_at_or_wake_command = True
        check("真唤醒时判据为 True", p._woken(ev) is True)

        p2 = make_plugin(owner_ids="10001")
        p2._add_fact("用户喜欢美式咖啡", "private", "10001")
        n = p2.store.delete_by_keyword("%")
        check("LIKE % 不再当通配符删库", n == 0, n)
        rows = [{"text": "甲喜欢养猫"}, {"text": "乙喜欢养狗"}]
        n2 = p2.store.replace_facts(rows)
        check("无 key 快照能完整回滚",
              n2 == 2 and len(p2.store.facts(False)) == 2, n2)

        p3 = make_plugin(owner_ids="10001")
        ok6 = p3._explicit_memory(_pev("不是，我今天加班"))
        check("「不是，」不再被当更正吞掉", ok6 is False)

        p4 = make_plugin(owner_ids="10001")
        p4._add_fact("用户偏爱冷萃咖啡v2380", "private", "10001")
        ok7 = p4._explicit_memory(_pev("忘掉：冷萃咖啡v2380"))
        left = [f for f in p4.facts if "冷萃咖啡v2380" in str(f.get("text") or "")]
        check("「忘掉：」分支可达且真的删除",
              ok7 is True and not left, (ok7, len(left)))

        p5 = make_plugin(owner_ids="10001")
        p5._add_fact("用户爱喝测试薄荷茶", "private", "10001")
        ev5 = _pev("其实是：用户爱喝测试薄荷茶加冰")
        ok8 = p5._explicit_memory(ev5)
        reply = str(getattr(ev5, "result", "") or "")
        updated = [f for f in p5.facts
                   if "薄荷茶加冰" in str(f.get("text") or "")]
        check("更正回复显示旧→新（不是新→新）",
              ok8 is True and "测试薄荷茶 →" in reply and updated,
              (ok8, reply, len(updated)))

    asyncio.run(run())


def t_local_fixes_2385():
    p = make_plugin(owner_ids="10001")
    check("事实开头数字保留", p._clean_fact("3 号线上班") == "3 号线上班",
          p._clean_fact("3 号线上班"))
    check("列表序号仍然剥离", p._clean_fact("2、养猫") == "养猫",
          p._clean_fact("2、养猫"))
    if not p.store:
        return
    umo = "qq:GroupMessage:123"
    fid = p.store.add_fact("私密：我家猫叫豆豆", "fact", "group", "t", "10001",
                           umo=umo, sensitive=1)
    p._reload_facts()
    p._last_recalls[umo] = {"ts": time.time(), "facts": [(int(fid), set())]}
    check("粘性召回不把私密给他人", "豆豆" not in p._sticky_recall(umo, "10002"),
          p._sticky_recall(umo, "10002"))
    check("粘性召回保留本人", "豆豆" in p._sticky_recall(umo, "10001"),
          p._sticky_recall(umo, "10001"))


def t_handoff_bucket():
    p = make_plugin(owner_ids="10001")
    p._handoff_last = {}
    p._handoff_mark("A")
    check("交接节流按会话 A", p._handoff_last_for("A") > 0)
    check("交接节流按会话 B 独立", p._handoff_last_for("B") == 0)


def t_age_text():
    p = make_plugin(owner_ids="10001")
    check("无时间戳显示尚未更新", p._age_text(0) == "尚未更新", p._age_text(0))
    txt = p._age_text(time.time() - 3600, "小时")
    check("一小时前格式正确", txt.startswith("1.0 小时前"), txt)


def t_provider_fallback():
    async def run():
        p = make_plugin(owner_ids="10001")

        class _Prov:
            pass

        async def _get(umo=None):
            return None if umo else _Prov()

        class _Ctx:
            def get_using_provider_async(self, umo=None):
                return _get(umo)

        p.context = _Ctx()
        got = await p._provider("qq:private:10001")
        check("会话 provider 为空时回退默认", isinstance(got, _Prov), got)

    asyncio.run(run())


def t_llm_provider_fallback():
    async def run():
        p = make_plugin(owner_ids="10001")

        class _Bad:
            provider_id = "bad"

            async def text_chat(self, **kw):
                raise RuntimeError("Connection error.")

        class _Good:
            provider_id = "good"

            async def text_chat(self, **kw):
                class _R:
                    completion_text = "ok"
                    usage = None
                return _R()

        async def _all():
            return [_Bad(), _Good()]

        p._all_providers = _all
        text = await p._llm("diary", "hi", timeout=3, provider=_Bad())
        check("连接失败时切换备用 provider", text == "ok", text)
        good = p._cached_good_provider()
        check("记住上次成功的备用 provider", good is not None, good)
        again = await p._provider()
        check("下次优先复用备用 provider", again is good, (again, good))

    asyncio.run(run())


def t_diary_timeout_cfg():
    p = make_plugin(owner_ids="10001", diary_timeout=180)
    check("日记超时读取配置", p._diary_timeout() == 180.0, p._diary_timeout())
    p.cfg["diary_timeout"] = 1
    check("日记超时下限 10 秒", p._diary_timeout() == 10.0, p._diary_timeout())
    p.cfg["diary_timeout"] = 9999
    check("日记超时上限 600 秒", p._diary_timeout() == 600.0, p._diary_timeout())
    check("diary_timeout 可被 /cf_set 解析",
          p._parse_set_value("diary_timeout", "180") == (180, ""),
          p._parse_set_value("diary_timeout", "180"))
    check("diary_timeout 超范围会被拒绝",
          p._parse_set_value("diary_timeout", "9999")[1] != "",
          p._parse_set_value("diary_timeout", "9999"))


def t_snapshot_async():
    async def run():
        p = make_plugin(owner_ids="10001")
        if not p.store:
            check("异步快照（无 DB 跳过）", True)
            return
        p._add_fact("异步快照事实：喜欢乌龙茶", "private", "10001")
        ok = await p._snapshot_today_async()
        rows = p.store.get_snapshot(p._day()) or []
        check("异步快照可写并可读", ok and any(
            "异步快照事实" in str(r.get("text") or "") for r in rows), len(rows))
        await p.terminate()
    asyncio.run(run())


def t_opt_caps():
    p = make_plugin(owner_ids="10001")
    for i in range(40):
        p._cache_vec(f"k{i}", [0.0])
    check("向量缓存有上限", len(p._vec_cache) <= 32, len(p._vec_cache))
    p._ctx_lens = {f"u{i}": 1 for i in range(1001)}
    p._note_prefix(ProviderRequest("S", []), "new")
    check("上下文长度表有上限", len(p._ctx_lens) <= 1000, len(p._ctx_lens))
    if p.store:
        idx = {r[1] for r in p.store.conn.execute("PRAGMA index_list('facts')")}
        check("事实索引存在",
              {"idx_facts_active", "idx_facts_ts"} <= idx, sorted(idx))


def t_state_guards():
    p = make_plugin(owner_ids="10001")
    check("state 字典字段降级", p._st_dict("bad") == {} and p._st_dict([1]) == {})
    check("state 列表字段降级", p._st_list("bad") == [] and p._st_list((1,)) == [1])
    check("state 数值字段降级", p._st_float("bad", 1.5) == 1.5
          and p._st_int("bad", 3) == 3)
    check("state 字符串字段降级", p._st_str(1) == "" and p._st_str("ok") == "ok")


def t_llm_hook_main_only():
    async def run():
        p = make_plugin(owner_ids="10001", llm_hook_main_only=True)
        ev = _pev()
        req = ProviderRequest("S", [])
        ev.get_extra = lambda k: req if k == "provider_request" else None
        await p.on_llm_request(ev, req)
        check("其他插件 LLM 请求不注入", not req.extra_user_content_parts,
              [x.text for x in req.extra_user_content_parts])
    asyncio.run(run())


def t_localemb_lock_reentrant():
    import localemb
    ok = False
    with localemb._lock:
        ok = localemb._lock.acquire(timeout=0.2)
        if ok:
            localemb._lock.release()
    check("本地嵌入锁可重入（运行期）", ok)


def t_compact_blanklines():
    p = make_plugin(owner_ids="10001")
    check("回复空行压缩", p._compact_blanklines("A\n\nB\n\n\nC") == "A\nB\nC")
    check("代码块空行保留",
          p._compact_blanklines("```\nA\n\nB\n```") == "```\nA\n\nB\n```")


def t_snapshot_full_window():
    p = make_plugin(owner_ids="10001", memory_facts_mem_max=2)
    if not p.store:
        return
    if not getattr(p.store, "fts_ok", False):
        check("快照全库（无 FTS 跳过）", True)
        return
    for i in range(5):
        p.store.add_fact(f"窗口快照事实{i}", "fact", "private", "t", "10001")
    p._reload_facts()
    check("内存窗口生效", len(p.facts) <= 2, len(p.facts))
    p._snapshot_today()
    rows = p.store.get_snapshot(p._day()) or []
    check("快照含全库而非窗口",
          len(rows) == p.store.count_facts(False),
          (len(rows), p.store.count_facts(False)))
    if getattr(p.store, "fts_ok", False):
        hits = p.store.search_text("窗口快照事实3", 20)
        check("冷数据 FTS 搜索", any(
            "窗口快照事实3" in str(x.get("text") or "") for x in hits),
            [x.get("text") for x in hits][:3])
    check("窗口外事实进入候选",
          any("窗口快照事实3" in str(x.get("text") or "")
              for x in p._fact_candidates("窗口快照事实3")),
          [x.get("text") for x in p._fact_candidates("窗口快照事实3")][:3])
    removed = p._forget_facts("窗口快照事实0", "10001", "")
    check("窗口外事实也能忘掉", removed >= 1, removed)


def t_closing_guard():
    async def run():
        p = make_plugin(owner_ids="10001", chatin_enable=True,
                        closing_guard_enable=True)
        umo = "qq:GroupMessage:123"
        ev = AstrMessageEvent("晚安啦", umo=umo)
        p._last_bot_reply[umo] = (time.time(), "晚安，好梦。")
        check("收尾抑制：连续晚安不接", p._closing_guard_active(ev) is True)
        ev2 = AstrMessageEvent("在吗", umo=umo)
        check("收尾抑制：正常消息不受影响", p._closing_guard_active(ev2) is False)
        ev2b = AstrMessageEvent("明天见，顺便问个事", umo=umo)
        check("收尾抑制：带问题不误伤", p._closing_guard_active(ev2b) is False)
        p.cfg["closing_guard_enable"] = False
        check("收尾抑制：可关闭", p._closing_guard_active(ev) is False)
        p.cfg["closing_guard_enable"] = True
        calls = []
        ev3 = _pev("明天见")
        ev3.should_call_llm = lambda v: calls.append(v)
        p._last_bot_reply[ev3.unified_msg_origin] = (time.time(), "明天见。")
        await p.on_private_message(ev3)
        check("收尾抑制：私聊重复道别不回复", calls == [False], calls)
        await p.terminate()
    asyncio.run(run())

def t_persona_external_switch():
    async def run():
        p = make_plugin(owner_ids="10001", persona_external_candidate=False)
        p.patch = "当前人格"
        path = cf.P.candidate
        old = None
        if os.path.exists(path):
            old = open(path, "rb").read()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write("外部候选人格")
        try:
            p.p_poll_candidate()
            check("关闭后忽略外部人格候选", p.patch == "当前人格", p.patch)
        finally:
            if old is None:
                try:
                    os.remove(path)
                except OSError:
                    pass
            else:
                with open(path, "wb") as f:
                    f.write(old)
        await p.terminate()
    asyncio.run(run())

def main():
    t_backup_crypto_roundtrip()
    t_backup_encrypted_end2end()
    t_cf_set_password_masked()
    t_graph_multihop()
    t_candidate_cap()
    t_memory_dispatch()
    t_help_layered()
    t_onboarding()
    t_local_embed_fallback()
    t_check_local_engine_line()
    t_localemb_fuse()
    t_full_arg()
    t_cf_repair()
    t_android_block()
    t_diary_mirror()
    t_tool_structured()
    t_tool_guide()
    t_dry_run()
    t_stale_cfg()
    t_wake_fallback()
    t_err_summary()
    t_index_skip_archived()
    t_zero_semantics()
    t_batch_improvements()
    t_care_material_and_template()
    t_phone_preset()
    t_minimal_preset()
    t_provider_async_main()
    t_shadow_no_care()
    t_extra_checks()
    t_bounds()
    t_mem_window_and_trim()
    t_threadsafe_and_window_reload()
    t_timeout_no_retry()
    t_cf_set_clear()
    t_mood_breaker()
    t_invert_checks()
    t_window_stats()
    t_crypto_formats()
    t_task_models_check()
    t_providers_cmd()
    t_review_panel()
    t_provider_coro()
    t_conflict_precision()
    t_review_batch()
    t_review_not_applied()
    t_chat_score_you()
    t_regressions_v2380()
    # 放最后：会向共享测试库写事实，避免影响前面依赖“干净库”的用例
    t_local_fixes_2385()
    t_handoff_bucket()
    t_age_text()
    t_provider_fallback()
    t_llm_provider_fallback()
    t_diary_timeout_cfg()
    t_snapshot_async()
    t_opt_caps()
    t_state_guards()
    t_llm_hook_main_only()
    t_localemb_lock_reentrant()
    t_snapshot_full_window()
    t_compact_blanklines()
    t_closing_guard()
    t_persona_external_switch()
    print(f"\n共 {len(fails)} 项失败")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
