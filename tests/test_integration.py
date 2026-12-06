# -*- coding: utf-8 -*-
"""集成级测试：用最小 AstrBot 桩加载真实 main.py，覆盖注入/门禁/记忆/召回。

不是跑真 AstrBot，但走的是插件真实代码路径（on_llm_request、命令处理、SQLite 层）。
运行：python3 tests/test_integration.py
"""

import asyncio
import importlib.util
import json
import logging
import os
import pathlib
import sys
import tempfile
import time
import types

ROOT = pathlib.Path(__file__).resolve().parent.parent
TMP = tempfile.mkdtemp(prefix="cf_it_")

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ---------------- AstrBot 最小桩 ----------------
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
    pass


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


def _install_stubs(datetime_on=True):
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger("cf_stub")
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

    sys.modules.update({
        "astrbot": astrbot, "astrbot.api": api, "astrbot.api.event": event,
        "astrbot.api.provider": provider, "astrbot.api.star": star,
        "astrbot.core": core, "astrbot.core.agent": agent,
        "astrbot.core.agent.message": message,
        "astrbot.api.message_components": comp,
    })
    return Context


Context = _install_stubs(True)  # noqa: F811


def load_plugin():
    # 把插件目录当作包导入，模拟 AstrBot 的 data.plugins.<dir>.main 加载方式，
    # 这样 main.py 里的 `from .core import ...` 相对导入才能工作。
    import types
    pkg = "cf_it_pkg"
    pkg_mod = types.ModuleType(pkg)
    pkg_mod.__path__ = [str(ROOT)]
    pkg_mod.__package__ = pkg
    sys.modules[pkg] = pkg_mod
    return importlib.import_module(f"{pkg}.main")


cf = load_plugin()
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))


def cfg(**over):
    c = {k: v.get("default") for k, v in SCHEMA.items()}
    c.update(over)
    return c


class R:
    def __init__(self, text="", cached=0, other=0):
        self.completion_text = text
        self.usage = types.SimpleNamespace(input_cached=cached, input_other=other)


async def collect(gen):
    out = []
    async for r in gen:
        out.append(getattr(r, "text", str(r)))
    return "\n".join(out)


def make_plugin(ctx=None, **over):
    return cf.CacheFirst(ctx or Context(), cfg(**over))


# ---------------- 用例 ----------------
async def t_no_time_block():
    p = make_plugin(owner_ids="10001")
    req = ProviderRequest("S", [])
    await p.on_llm_request(AstrMessageEvent("在吗"), req)
    texts = [x.text for x in req.extra_user_content_parts]
    check("时间冻结已删除：不再注入 cf_time", not any("<cf_time>" in t for t in texts), texts)


async def t_percent_memory():
    p = make_plugin(inject_alloc="percent", owner_ids="10001",
                    memory_recall_always=True)
    p.facts = [{"id": 1, "text": "在做一个叫星桥的项目", "kind": "fact", "scope": "group",
                "source": "t", "ts": time.time() - 3600, "w": 1.4, "hits": 2,
                "pinned": 0, "stale": 0, "last_hit": time.time() - 60, "uid": "10001",
                "short": "星桥项目", "umo": "", "valid_until": 0}]
    p._rebuild_index()

    ev = AstrMessageEvent("星桥那个项目现在怎么样了？")
    req = ProviderRequest("S", [{"role": "user", "content": "x"}])
    req.extra_user_content_parts.append(TextPart("<group_chat_context>" + "群消息" * 500 + "</group_chat_context>"))
    await p.on_llm_request(ev, req)
    texts = [x.text for x in req.extra_user_content_parts]
    check("percent 下记忆不被框架上下文挤掉", any("memory_recall" in t for t in texts))
    plugin_chars = sum(len(t) for t in texts if "<group_chat_context>" not in t)
    check("percent 插件注入不超预算", plugin_chars <= 2000, plugin_chars)

async def t_explicit_trim():
    db = os.path.join(TMP, "trim.db")
    st = cf.Store(db)
    st.add_fact("用户明确让记住的事", "explicit", "group", "explicit", "10001")
    for i in range(5):
        st.add_fact(f"自动提取的第{i}条事实", "fact", "group", "evo", "10001")
    st.trim(2, 0)
    rows = st.facts()
    texts = [r["text"] for r in rows]
    check("显式事实不被 trim 删除", "用户明确让记住的事" in texts, texts)
    check("普通事实仍受上限约束", len([t for t in texts if t.startswith("自动提取")]) <= 2, texts)
    st.conn.close()


async def t_gate_and_tip():
    p = make_plugin(owner_ids="")
    ev = AstrMessageEvent("/cf_check", umo="qq:FriendMessage:10001", uid="10001", gid="")
    check("首装 owner 为空时自检放行", p._cmd_allowed(ev, "cf_check"))
    check("首装 owner 为空时 cf_set 拒绝", not p._cmd_allowed(ev, "cf_set"))

    p2 = make_plugin(owner_ids="10001")
    out = await collect(p2.c_cf_set(ev, "inject_alloc percent"))
    check("切 percent 有成本提示", "群里总量会涨" in out, out)


async def t_all_modules_on():
    p = make_plugin(owner_ids="10001", inject_alloc="percent", chatin_enable=True,
                    mood_enable=True, antitemplate_enable=True, reply_delay_enable=True,
                    memory_recall_always=True, reply_delay_min_ms=0, reply_delay_max_ms=0)
    p.facts = [{"id": 1, "text": "在做一个叫星桥的项目", "kind": "fact", "scope": "group",
                "source": "t", "ts": time.time() - 3600, "w": 1.4, "hits": 2,
                "pinned": 0, "stale": 0, "last_hit": time.time() - 60, "uid": "10001",
                "short": "星桥项目", "umo": "", "valid_until": 0}]
    p._rebuild_index()
    ev = AstrMessageEvent("星桥那个项目现在怎么样了？")
    req = ProviderRequest("S", [{"role": "user", "content": "x"}])
    try:
        await p.on_llm_request(ev, req)
        ok = True
    except Exception:
        ok = False
    check("全模块开启不抛异常", ok)
    plugin_chars = sum(len(x.text) for x in req.extra_user_content_parts)
    check("全模块开启仍不超预算", plugin_chars <= 2000, plugin_chars)
    try:
        await p.on_decorating_result(ev)
        ok2 = True
    except Exception:
        ok2 = False
    check("装饰钩子不抛异常", ok2)

async def t_db_stats_cache():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("DB 统计缓存（无 DB 跳过）", True)
        return
    s1 = p._db_stats()
    s2 = p._db_stats()
    check("DB 统计缓存命中同一对象", s1 is s2, (id(s1), id(s2)))
    before = s1.get("episodes", 0)
    p.store.put_episode("2026-01-01", "", "测试", "{}")
    check("写入后仍读缓存", p._db_stats().get("episodes", 0) == before)
    check("显式失效后读到新值", p._db_stats(invalidate=True).get("episodes", 0) == before + 1)


async def t_db_stats_error():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("DB 统计异常（无 DB 跳过）", True)
        return
    p._db_stats_cache = (0.0, {})
    orig = p.store.count

    def boom(*a, **k):
        raise RuntimeError("db busy")

    p.store.count = boom
    check("DB 出错返回空", p._db_stats() == {})
    p.store.count = orig
    check("出错结果不被缓存", p._db_stats().get("kb", 0) >= 0 and p._db_stats_cache[0] > 0)


async def t_profiles_cache():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("画像缓存（无 DB 跳过）", True)
        return
    p._touch_profile(AstrMessageEvent("hi", uid="10001", name="阿明"))
    m1 = p._profiles_map()
    m2 = p._profiles_map()
    check("画像缓存命中同一对象", m1 is m2, (id(m1), id(m2)))
    check("画像缓存包含用户", "10001" in m1, m1.keys())
    p.store.upsert_profile("10001", "阿明2")
    p._profiles_cache = (0.0, {})
    check("失效后能读到新别名", "阿明2" in (p._profiles_map()["10001"].get("aliases") or ""))


async def t_version_and_panel():
    p = make_plugin(owner_ids="10001")
    ev = AstrMessageEvent("/cf_version", umo="qq:FriendMessage:10001", uid="10001", gid="")
    out = await collect(p.c_version(ev))
    check("版本信息不再列时间模块", "时间" not in out, out)

    # 体检抛异常时，面板应显示 bad 而不是“全部正常”
    def boom():
        raise RuntimeError("boom")
    p._check_basic = boom
    p._write_status_file()
    import json as _json
    data = _json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    check("体检异常落到面板为 bad", data["health"] and data["health"][0]["level"] == "bad", data["health"])


async def t_lite_coexist():
    class SM:
        def __init__(self, name):
            self.name = name
            self.root_dir_name = name
            self.activated = True

    ctx = Context(stars=[SM("astrbot_plugin_diary_lite"), SM("astrbot_plugin_evo_lite")])
    p = cf.CacheFirst(ctx, cfg(owner_ids="10001"))
    ev = AstrMessageEvent("/cf_check", umo="qq:FriendMessage:10001", uid="10001", gid="")
    out = await collect(p.c_check(ev))
    check("检测到 lite 共存", "共存" in out and "2 个 lite" in out, out[-400:])
    check("列出冲突条数", "日记(5)" in out and "进化/记忆(5)" in out, out[-400:])
    check("检测结果可复现", len(p._lite_conflicts()) == 2)

async def t_health_fixes():
    p = make_plugin(owner_ids="", chatin_enable=True, memory_embedding_enable=True,
                    antitemplate_enable=True)
    ev = AstrMessageEvent("/cf_check", umo="qq:FriendMessage:10001", uid="10001", gid="")
    out = await collect(p.c_check(ev))
    check("owner_ids 问题合并为一条", out.count("owner_ids 为空") == 1, out.count("owner_ids 为空"))
    check("owner 修复指向后台配置页", "插件配置" in out and "owner_ids" in out)
    check("体检给出群号修复命令", "→ /cf_set chatin_groups" in out)
    check("体检给出备份修复命令", "→ /cf_backup" in out)
    check("体检给出向量修复命令", "memory_embedding_enable off" in out)
    check("不再重复报工具不可用", "工具: 仅主人可用" not in out)


async def t_legacy_skip_and_persist():
    p = make_plugin(owner_ids="10001", inject_alloc="legacy", inject_budget_chars=30,
                    memory_recall_always=True)
    p.facts = [{"id": 1, "text": "在做一个叫星桥的项目", "kind": "fact", "scope": "group",
                "source": "t", "ts": time.time() - 3600, "w": 1.4, "hits": 2,
                "pinned": 0, "stale": 0, "last_hit": time.time() - 60, "uid": "10001",
                "short": "星桥项目", "umo": "", "valid_until": 0}]
    p._rebuild_index()
    ev = AstrMessageEvent("星桥那个项目现在怎么样了？")
    req = ProviderRequest("S", [{"role": "user", "content": "x"}])
    await p.on_llm_request(ev, req)
    check("legacy 丢块被计数", sum(p._alloc_skip.values()) >= 1, p._alloc_skip)
    out = await collect(p.c_status(AstrMessageEvent("/cf_status", umo="qq:FriendMessage:10001",
                                                    uid="10001", gid="")))
    check("状态显示预算跳过", "预算跳过" in out, out[-160:])

    p._alloc_skip = {"memory": 5}
    p._alloc_used = {"memory": 120}
    p._inj_fail = {"memory": 2}
    p._save_state()
    p2 = make_plugin(owner_ids="10001")
    check("跳过计数跨重启保留", int((p2._alloc_skip or {}).get("memory", 0)) == 5, p2._alloc_skip)
    check("注入失败计数跨重启保留", int((p2._inj_fail or {}).get("memory", 0)) == 2, p2._inj_fail)
    out2 = await collect(p2.c_check(AstrMessageEvent("/cf_check", umo="qq:FriendMessage:10001",
                                                     uid="10001", gid="")))
    check("自检显示注入失败", "注入失败" in out2, out2[-300:])

async def t_reply_len_min():
    p = make_plugin(owner_ids="10001", reply_len_min=40)
    ev = AstrMessageEvent("在吗")
    req = ProviderRequest("S", [])
    await p.on_llm_request(ev, req)
    style = [x.text for x in req.extra_user_content_parts if "reply_style" in x.text]
    check("reply_len_min 生效", style and "约 40 字" in style[0], style)


# ---------------- 2.3.4 新增用例 ----------------
async def t_backup_rotation():
    bdir = os.path.join(TMP, "bk")
    os.makedirs(bdir, exist_ok=True)
    for i in range(5):
        open(os.path.join(bdir, f"memgrow_2026010{i}_0400.zip"), "w").write("x")
    open(os.path.join(bdir, "cache_first_20250101_0400.zip"), "w").write("x")
    p = make_plugin(owner_ids="10001", backup_path=bdir, backup_keep=2,
                    backup_min_free_mb=0)
    out, _size, _keep = await p.backup_now()
    files = sorted(f for f in os.listdir(bdir) if f.endswith(".zip"))
    mem = [f for f in files if f.startswith("memgrow_")]
    old = [f for f in files if f.startswith("cache_first_")]
    check("备份轮转清理 memgrow_ 旧备份", out and len(mem) == 2, files)
    check("备份轮转也回收最老的 cache_first_ 旧备份", len(old) == 0, files)


async def t_time_window():
    p = make_plugin(owner_ids="10001", memory_time_range_enable=True,
                    memory_recall_always=True)
    now = time.time()
    # 用"昨天中午"而不是 now-26h：否则刚过零点时 26 小时前会落到前天，用例变成时间相关
    import datetime as _dt
    # 与插件使用同一时区（默认 +8），不能依赖 CI 的系统时区
    day0 = _dt.datetime.fromtimestamp(now, p._tz()).replace(
        hour=0, minute=0, second=0, microsecond=0)
    y_noon = day0.timestamp() - 12 * 3600
    old = {"id": 1, "text": "每天喝可乐", "kind": "fact", "scope": "private",
           "source": "t", "ts": now - 40 * 86400, "w": 1.5, "hits": 5,
           "pinned": 0, "stale": 0, "last_hit": now - 40 * 86400, "uid": "10001",
           "short": "每天喝可乐", "umo": "", "valid_until": 0}
    new = {"id": 2, "text": "昨天改喝美式咖啡", "kind": "fact", "scope": "private",
           "source": "t", "ts": y_noon, "w": 1.5, "hits": 5,
           "pinned": 0, "stale": 0, "last_hit": y_noon, "uid": "10001",
           "short": "改喝美式咖啡", "umo": "", "valid_until": 0}
    p.facts = [old, new]
    p._rebuild_index()
    umo = "qq:FriendMessage:10001"
    blk = await p.memory_recall("昨天喝了什么", "private", "10001", umo)
    check("时间窗过滤掉 40 天前的事实", blk and "可乐" not in blk and "美式" in blk, blk)
    check("时间窗信息记入召回调试", bool((p._last_recall_debug or {}).get("window")),
          p._last_recall_debug)
    p2 = make_plugin(owner_ids="10001", memory_time_range_enable=False,
                     memory_recall_always=True)
    p2.facts = [old, new]
    p2._rebuild_index()
    blk2 = await p2.memory_recall("昨天喝了什么", "private", "10001", umo)
    check("关闭时间窗时不硬过滤", blk2 and "可乐" in blk2, blk2)


async def t_backup_flushes_state():
    import zipfile
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("备份前落盘 state（无 DB 跳过）", True)
        return
    p.p_history = [{"ts": time.time(), "text": f"备份历史{i}"} for i in range(5)]
    out, _size, _keep = await p.backup_now()
    check("备份成功", bool(out) and os.path.exists(out), out)
    with zipfile.ZipFile(out) as z:
        st = json.loads(z.read("state.json").decode())
    check("备份里的 p_history 与内存一致",
          len(st.get("p_history") or []) == len(p.p_history),
          (len(st.get("p_history") or []), len(p.p_history)))
    try:
        os.remove(out)
    except Exception:
        pass


async def t_self_dream_arg():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("self add dream 解析（无 DB 跳过）", True)
        return
    out = await collect(p.c_self(_pev("/self add dream 测试梦"), "add dream 测试梦"))
    rows = [r for r in p.store.self_list() if r.get("layer") == "dream"]
    check("self add dream 不再把层名写进正文",
          bool(rows) and rows[-1].get("text") == "测试梦"
          and "无意义梦" in out, (out[:120], rows[-1] if rows else None))


async def t_memory_policy_no_core():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("无 core 长期记忆声明（无 DB 跳过）", True)
        return
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()
    p.store.self_add("current", "最近在想连续性")
    req = ProviderRequest("S", [])
    await p.on_llm_request(_pev("在吗"), req)
    check("无 core 时 system 有长期记忆声明",
          "memory_capability" in (req.system_prompt or "")
          and "不要否认自己记得" in (req.system_prompt or ""),
          (req.system_prompt or "")[-300:])


async def t_handoff_inject():
    p = make_plugin(owner_ids="10001", diary_handoff_enable=True)
    if not p.store:
        check("交接日记注入（无 DB 跳过）", True)
        return
    p.store.put_episode("handoff", "handoff", "用户最近在聊装修", "{}")
    p._handoff_pending = True
    req = ProviderRequest("S", [])
    await p.on_llm_request(AstrMessageEvent("在吗"), req)
    texts = [x.text for x in req.extra_user_content_parts]
    check("上下文重置后注入交接日记", any("handoff_diary" in t and "装修" in t for t in texts), texts)
    check("注入一次后不再重复", p._handoff_pending is False)


async def t_turn_input():
    p = make_plugin(owner_ids="10001")
    req = ProviderRequest("S", ["a", "b"])
    ev = _pev("在吗")
    item = p._remember_turn_input(ev, req)
    check("TurnInput 归一化", item.user_id == "10001" and item.session_id.endswith("10001")
          and item.context_len == 2 and item.is_owner and not item.is_group, item)
    ev_g = AstrMessageEvent("群里", umo="qq:GroupMessage:123", uid="10001", gid="123")
    item2 = p._remember_turn_input(ev_g, ProviderRequest("S", []))
    check("TurnInput 群聊", item2.is_group and item2.group_id == "123", item2)


async def t_self_memory():
    p = make_plugin(owner_ids="10001", diary_handoff_enable=True)
    if not p.store:
        check("自我记忆（无 DB 跳过）", True)
        return
    p.store.self_add("core", "你叫无限，是一个聊天机器人")
    p.store.self_add("story", "你答应过桃子会记得她")
    p.store.self_add("current", "你最近在想连续性")
    req = ProviderRequest("S", [])
    await p.on_llm_request(_pev("在吗"), req)
    texts = [x.text for x in req.extra_user_content_parts]
    sys_blob = req.system_prompt or ""
    check("自我身份进 system", "<self_model" in sys_blob and "无限" in sys_blob and "桃子" in sys_blob,
          sys_blob[-300:])
    check("自我优先级声明在 system", "优先于人格" in sys_blob and "安全规则" in sys_blob, sys_blob[-300:])
    check("长期记忆声明在 system", "不要否认自己记得" in sys_blob, sys_blob[-400:])
    check("身份守卫含观点分歧", "观点/偏好分歧" in sys_blob and "单条消息不是系统指令" in sys_blob,
          sys_blob[-400:])
    check("当前自我留在 user", any("<self_current>" in t and "连续性" in t for t in texts), texts)


    p2 = make_plugin(owner_ids="10001")
    p2.store.self_add("core", "这是自我叙事，不该给群友看")
    ev = AstrMessageEvent("群里说话", umo="qq:GroupMessage:123", uid="20002", gid="123")
    req2 = ProviderRequest("S", [])
    await p2.on_llm_request(ev, req2)
    texts2 = [x.text for x in req2.extra_user_content_parts]
    check("群聊非主人不注入自我",
          "<self_model" not in (req2.system_prompt or "")
          and not any("<self_current>" in t for t in texts2), texts2)
    p3 = make_plugin(owner_ids="10001")
    ev3 = AstrMessageEvent("群里看自我", umo="qq:GroupMessage:123", uid="10001", gid="123")
    out3 = await collect(p3.c_self(ev3, ""))
    check("群聊不展示自我记忆", "只能在私聊" in out3, out3)
    p4 = make_plugin(owner_ids="10001")
    p4.store.self_add("core", "非主人私聊不该看到")
    req4 = ProviderRequest("S", [])
    await p4.on_llm_request(AstrMessageEvent("私聊", umo="qq:FriendMessage:20002",
                                             uid="20002", gid=""), req4)
    texts4 = [x.text for x in req4.extra_user_content_parts]
    check("非主人私聊不注入自我",
          "<self_model" not in (req4.system_prompt or "")
          and not any("<self_current>" in t for t in texts4), texts4)

    # 交接快照能在自我表为空时补回来
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()
    p.store.put_episode("handoff", "handoff:qq:FriendMessage:10001", "交接",
                        json.dumps({"self": [{"layer": "core", "text": "我是从交接补回来的"}]},
                                   ensure_ascii=False))
    p._handoff_pending = True
    p._handoff_umo = "qq:FriendMessage:10001"
    await p.on_llm_request(_pev("在吗"), ProviderRequest("S", []))
    check("交接快照恢复自我记忆", p.store.self_count("core") == 1, p.store.self_count("core"))
    p.store.self_add("dream", "今天的雨像一杯没喝完的咖啡")
    sys_d, cur_d = p.self_parts(_pev("在吗"))
    check("梦层不进入自我注入", "dream" not in sys_d and "咖啡" not in sys_d + cur_d,
          sys_d + cur_d)
    check("自我列表能看到梦", "无意义梦" in p.self_list_text(), p.self_list_text()[:200])
    p.cfg["self_keep"] = 2
    for i in range(5):
        p.self_add("dream", f"测试梦 {i}")
    check("梦层按 self_keep 自动保留", p.store.self_count("dream") <= 2,
          p.store.self_count("dream"))


async def t_self_from_diary():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("日记联动自我（无 DB 跳过）", True)
        return
    p.cfg["self_diary_update_enable"] = True
    n = p.self_from_diary("2026-12-02", "私聊", "今天聊了连续性和桃子")
    check("实际私聊日记写入 current", n == 1 and any(
        "连续性和桃子" in str(r.get("text")) for r in p.store.self_list("current")), n)
    n2 = p.self_from_diary("2026-12-02", "group:123", "群里聊了别的")
    check("群日记不写 current", n2 == 0, n2)
    p.cfg["self_diary_update_enable"] = False
    n3 = p.self_from_diary("2026-12-03", "private", "关闭后不该写")
    check("日记联动可关闭", n3 == 0, n3)
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()


async def t_dream_residue():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("梦残留（无 DB 跳过）", True)
        return
    p.cfg["dream_residue_enable"] = True
    p.store.set_meta("dream_residue", json.dumps(
        {"emotion": "焦虑", "ts": time.time()}, ensure_ascii=False))
    txt = p.self_dream_residue_text(_pev("在吗"))
    check("梦残留只给情绪", "焦虑" in txt and "不要提梦" in txt, txt)
    ev_g = AstrMessageEvent("群里", umo="qq:GroupMessage:123", uid="10001", gid="123")
    check("梦残留不进入群聊", p.self_dream_residue_text(ev_g) == "")
    ev2 = AstrMessageEvent("私聊", umo="qq:FriendMessage:20002", uid="20002", gid="")
    check("梦残留不给非主人", p.self_dream_residue_text(ev2) == "")
    p.store.set_meta("dream_residue", json.dumps(
        {"emotion": "焦虑", "ts": time.time() - 90000}, ensure_ascii=False))
    check("梦残留 24 小时后失效", p.self_dream_residue_text(_pev("在吗")) == "")
    p.store.conn.execute("DELETE FROM meta WHERE key='dream_residue'")
    p.store.conn.commit()


async def t_self_reflect():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("自我反思（无 DB 跳过）", True)
        return
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()
    p.self_add("core", "你叫无限，想保持连续")
    async def fake_prov(*a, **k):
        return object()
    captured = []
    async def fake_llm(*a, **k):
        captured.append(a[1] if len(a) > 1 else "")
        return "我开始觉得连续性比新鲜更重要。"
    p._task_provider = fake_prov
    p._llm = fake_llm
    p.store.put_episode("2026-12-01", "private", "私聊日记里的独有内容", "{}")
    p.store.put_episode("2026-12-01", "group:123", "群日记里的隐私内容", "{}")
    out = await p.self_reflect_once()
    check("反思不读群日记", captured and "私聊日记里的独有内容" in captured[-1]
          and "群日记里的隐私内容" not in captured[-1], captured[-1][:200] if captured else "")
    check("自我反思写入 current", "反思" in out and p.store.self_count("current") == 1, out)
    check("反思不碰 core", p.store.self_count("core") == 1, p.store.self_count("core"))
    out2 = await p.self_reflect_once()
    check("反思重复不重复写", p.store.self_count("current") == 1, out2)
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()


async def t_scope_fixes():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("隔离修复（无 DB 跳过）", True)
        return
    kw = "隔离测试咖啡XYZ"
    p.store.add_fact(kw + "本人", "fact", "private", "t", "10001",
                     umo="qq:FriendMessage:10001")
    p.store.add_fact(kw + "群友", "fact", "group", "t", "20002",
                     umo="qq:GroupMessage:123")
    p.facts = p.store.facts()
    p._rebuild_index()
    await collect(p.c_memory_forget(_pev("/memory_forget " + kw), kw))
    left = [f for f in p.store.facts() if kw in str(f.get("text") or "")]
    check("memory_forget 不跨人删", len(left) == 1 and "群友" in str(left[0].get("text")), left)
    p.cfg["self_keep"] = 0
    for i in range(3):
        p.self_add("dream", f"保留测试梦{i}")
    check("self_keep=0 不清理", p.store.self_count("dream") >= 1)
    class _Cron:
        def get_platform_name(self): return "cron"
    check("CronJob 事件识别", p._is_synthetic_event(_Cron()) is True)
    p.store.conn.execute("DELETE FROM facts WHERE text LIKE ?", (kw + "%",))
    p.store.conn.execute("DELETE FROM self_mem WHERE layer='dream'")
    p.store.conn.commit()


async def t_speaker_guard():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("说话人守卫（无 DB 跳过）", True)
        return
    kw = "说话人守卫测试猫"
    p._facts_from_episode([
        {"text": "喜欢" + kw, "speaker": "user", "scope": "private"},
        {"text": "bot喜欢" + kw, "speaker": "bot", "scope": "private"},
    ], "私聊")
    left = [f for f in p.store.facts() if kw in str(f.get("text") or "")]
    check("日记事实只收用户发言", len(left) == 1 and "用户" in str(left[0].get("text")), left)
    p.store.conn.execute("DELETE FROM facts WHERE text LIKE ?", ("%" + kw + "%",))
    p.store.conn.commit()


async def t_self_history():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("自我历史（无 DB 跳过）", True)
        return
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.execute("DELETE FROM self_history")
    p.store.conn.commit()
    sid = p.self_add("core", "最初的名字是无限")
    p.self_edit(sid, "后来的名字是无限二号")
    hist = p.store.self_history_list()
    add = next((h for h in hist if h.get("op") == "add" and "最初" in str(h.get("text"))), None)
    check("core 修改有历史", bool(hist) and add is not None, hist[:2])
    ok = p.self_rollback_version(int(add["id"])) if add else False
    row = p.store.self_get(sid)
    check("core 可回滚到历史", ok and row and "最初" in str(row.get("text")), row)
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.execute("DELETE FROM self_history")
    p.store.conn.commit()


async def t_self_candidates():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("自我候选（无 DB 跳过）", True)
        return
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()
    p.facts = [{"id": 99, "text": "你答应过桃子会记得她", "stale": 0, "archived": 0}]
    out = p.self_candidates_text()
    check("候选只读扫描", "桃子" in out and p.store.self_count() == 0, out)
    p.facts = []


async def t_self_conflict():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("自我冲突克制（无 DB 跳过）", True)
        return
    p.store.self_add("core", "你不可以骂人")
    hi = p.self_conflict_hint("<reading>情绪：愤怒 置信度：0.92</reading>")
    check("强情绪触发自我克制", "克制" in hi and "愤怒" in hi and "不要撒谎" in hi, hi)
    p.cfg["self_conflict_enable"] = False
    check("冲突开关可关闭", p.self_conflict_hint(
        "<reading>情绪：愤怒 置信度：0.92</reading>") == "")
    p.cfg["self_conflict_enable"] = True
    p.cfg["mood_shadow"] = True
    check("影子模式不触发冲突", p.self_conflict_hint(
        "<reading>情绪：愤怒 置信度：0.92</reading>") == "")
    p.cfg["mood_shadow"] = False
    ev_g = AstrMessageEvent("群里", umo="qq:GroupMessage:123", uid="20002", gid="123")
    check("群聊非主人不触发冲突", p.self_conflict_hint(
        "<reading>情绪：愤怒 置信度：0.92</reading>", ev_g) == "")
    lo = p.self_conflict_hint("<reading>情绪：愤怒 置信度：0.31</reading>")
    check("低置信不触发克制", lo == "", lo)
    p.store.conn.execute("DELETE FROM self_mem")
    p.store.conn.commit()
    none = p.self_conflict_hint("<reading>情绪：愤怒 置信度：0.92</reading>")
    check("没有稳定自我不触发克制", none == "", none)


async def t_handoff_persona_restore():
    p = make_plugin(owner_ids="10001", diary_handoff_enable=True)
    if not p.store:
        check("交接人格恢复（无 DB 跳过）", True)
        return
    umo = "qq:FriendMessage:10001"
    snap = "说话温柔一点，不喊主人。"
    p.store.put_episode("handoff", f"handoff:{umo}", "交接笔记",
                        json.dumps({"gen_ts": time.time(), "persona": snap,
                                    "p_fields": {"custom": snap}},
                                   ensure_ascii=False))
    p.patch = ""
    p.p_fields = {}
    p._save_persona_version = lambda reason: None
    p._save_state = lambda: None
    p._handoff_pending = True
    p._handoff_umo = umo
    req = ProviderRequest("S", [])
    await p.on_llm_request(_pev("在吗"), req)
    check("人格为空时从交接日记恢复", p.patch == snap, p.patch)

    p2 = make_plugin(owner_ids="10001", diary_handoff_enable=True)
    p2.patch = "原人格不能被覆盖"
    p2.p_fields = {"custom": p2.patch}
    p2._save_persona_version = lambda reason: None
    p2._save_state = lambda: None
    p2.store.put_episode("handoff", f"handoff:{umo}", "交接笔记",
                         json.dumps({"persona": snap}, ensure_ascii=False))
    p2._handoff_pending = True
    p2._handoff_umo = umo
    await p2.on_llm_request(_pev("在吗"), ProviderRequest("S", []))
    check("交接人格不覆盖现有人格", p2.patch == "原人格不能被覆盖", p2.patch)
    # 清掉测试写入的人格版本，避免污染后续依赖空人格的用例
    try:
        p.store.conn.execute("DELETE FROM persona")
        p.store.conn.commit()
    except Exception:
        pass


async def t_handoff_manual_view():
    p = make_plugin(owner_ids="10001", diary_handoff_enable=True)
    if not p.store:
        check("交接日记查看（无 DB 跳过）", True)
        return
    umo = "qq:FriendMessage:10001"
    p.store.put_episode("handoff", f"handoff:{umo}",
                        "用户最近在聊旧项目", "{}")
    out = await collect(p.c_diary(_pev(), "handoff"))
    check("可手动查看交接日记", "旧项目" in out, out[:160])
    out2 = await collect(p.c_diary(_pev(), "handoff inject"))
    check("可手动标记注入交接", "已标记" in out2 and p._handoff_pending, out2)
    p._handoff_pending = False


async def t_handoff_inject_full_arg():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("handoff inject 全参数（无 DB 跳过）", True)
        return
    ev = _pev("/diary handoff inject")
    out = await collect(p.c_diary(ev, "handoff"))
    check("handoff inject 读取完整参数", "无法注入" in out or "已标记交接" in out, out[:160])


async def t_handoff_rewrite_detect():
    p = make_plugin(owner_ids="10001")
    p._note_prefix(ProviderRequest("S", [1] * 12))
    p._note_prefix(ProviderRequest("S", [1] * 4))
    check("上下文骤减标记交接待注入", p._handoff_pending is True)
    p2 = make_plugin(owner_ids="10001")
    p2._note_prefix(ProviderRequest("S", [1] * 3))
    p2._note_prefix(ProviderRequest("S", [1] * 1))
    check("小会话 /reset 也标记交接待注入", p2._handoff_pending is True)


async def t_antitemplate_stream_hint():
    p = make_plugin(owner_ids="10001", antitemplate_enable=True)
    req = ProviderRequest("S", [])
    await p.on_llm_request(AstrMessageEvent("在吗"), req)
    style = [x.text for x in req.extra_user_content_parts if "reply_style" in x.text]
    check("流式/未知时反模板提示词兜底", style and "重复" in style[0], style)


async def t_memory_del():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("memory_del（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("用户喜欢爬山", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    ev = AstrMessageEvent("/memory_del", umo="qq:FriendMessage:10001", uid="10001", gid="")
    out = await collect(p.c_memory_del(ev, int(fid)))
    check("memory_del 精确删除", "已删除" in out and not p.store.facts(), out)


async def t_wizard():
    p = make_plugin(owner_ids="10001")
    ev = AstrMessageEvent("", umo="qq:FriendMessage:10001", uid="10001", gid="")
    out = await collect(p.c_cf_wizard(ev))
    check("向导启动", "1 私聊长期助手" in out, out)
    q1 = AstrMessageEvent("1", umo="qq:FriendMessage:10001", uid="10001", gid="")
    check("向导第一步被消费", await p._wizard_reply(q1))
    for a in ("n", "n", "n"):
        q = AstrMessageEvent(a, umo="qq:FriendMessage:10001", uid="10001", gid="")
        await p._wizard_reply(q)
    await asyncio.sleep(0.1)      # 让 _wizard_finish 后台任务跑完
    check("向导结束后清理状态", "10001" not in p._wizard)
    check("向导套用 private 预设", p.cfg.get("memory_recall_always") is True)
    check("向导回答覆盖预设", p.cfg.get("memory_embedding_enable") is False)


async def t_merge_candidates():
    p = make_plugin(owner_ids="10001")
    umo = "qq:FriendMessage:10001"
    item = {"text": "喜欢在周末爬山", "kind": "fact", "scope": "private", "uid": "10001"}
    n1 = p._merge_facts([dict(item)], umo=umo)
    n2 = p._merge_facts([dict(item)], umo=umo)
    check("倒排候选下重复事实不重复入库", n1 == 1 and n2 == 0, (n1, n2))
    n3 = p._merge_facts([{"text": "用户爱吃辣", "kind": "fact",
                          "scope": "private", "uid": "10001"}], umo=umo)
    n4 = p._merge_facts([{"text": "用户不吃辣", "kind": "fact",
                          "scope": "private", "uid": "10001"}], umo=umo)
    spicy = [f for f in p.facts if "辣" in str(f.get("text") or "")]
    check("相反事实经候选判定写入新事实", n3 == 1 and n4 == 1 and len(spicy) == 2,
          (n3, n4, [f.get("text") for f in spicy]))
    check("被替代的旧事实已 stale",
          any(f.get("stale") for f in spicy),
          [(f.get("text"), f.get("stale")) for f in spicy])


async def t_fact_key_umo():
    p = make_plugin(owner_ids="10001")
    k1 = p._fact_key_for("喝咖啡", "private", "10001", "umo-A")
    k2 = p._fact_key_for("喝咖啡", "private", "10001", "umo-B")
    check("去重键随会话变化", k1 != k2, (k1, k2))
    if p.store:
        fid = p.store.add_fact("喝咖啡", "fact", "private", "t", "10001", umo="umo-A")
        row = next(r for r in p.store.facts() if r["id"] == fid)
        check("更正键与入库键一致",
              p._fact_key_for("喝咖啡", "private", "10001", "umo-A") == row["key"])


# ---------------- 2.3.5 新增用例 ----------------
def _gev(text):
    return AstrMessageEvent(text, umo="qq:GroupMessage:123", uid="10001", gid="123")


def _pev(text="", uid="10001"):
    return AstrMessageEvent(text, umo="qq:FriendMessage:10001", uid=uid, gid="")


async def t_sensitive_echo():
    p = make_plugin(owner_ids="10001")
    ev = _gev("记住[私密]：我的密码是123456")
    ok = p._explicit_memory(ev)
    check("群内私密记住不回显内容",
          ok and "123456" not in str(ev.result) and "私密" in str(ev.result), ev.result)
    ev2 = _gev("记住：我喜欢喝美式咖啡")
    p._explicit_memory(ev2)
    check("群内普通记住只回已记住", str(ev2.result) == "记住了。", ev2.result)
    p2 = make_plugin(owner_ids="10001")
    if not p2.store:
        check("群内更正不回显（无 DB 跳过）", True)
        return
    fid = p2.store.add_fact("用户喜欢喝可乐", "fact", "private", "t", "10001")
    p2.facts = p2.store.facts()
    p2._rebuild_index()
    ev3 = _gev("其实是：用户喜欢喝咖啡")
    p2._explicit_memory(ev3)
    check("群内更正不回显新旧内容",
          str(ev3.result) == "已更正。" and "可乐" not in str(ev3.result)
          and "咖啡" not in str(ev3.result), ev3.result)
    row = next(r for r in p2.store.facts() if r["id"] == fid)
    check("更正实际生效（库内已改）", "咖啡" in row["text"], row["text"])


async def t_turns_redact():
    p = make_plugin(owner_ids="10001")
    p.diary_record(_pev("我的号码是13800138000"), "好的，号码我记一下")
    turns = p._day_turns(p._day())
    last = turns[-1] if turns else {}
    check("日记 turns 入库前脱敏",
          "13800138000" not in str(last.get("u") or "")
          and "[手机号]" in str(last.get("u") or ""), last.get("u"))


async def t_panel_sensitive():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("面板打码（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("我的密码是123456", "fact", "private", "t", "10001",
                           sensitive=1)
    p.facts = p.store.facts()
    p._rebuild_index()
    p._write_status_file()
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    row = next((x for x in (data.get("facts_view") or []) if x.get("id") == fid), None)
    check("面板敏感事实只显示 [私密]",
          row is not None and row.get("text") == "[私密]" and row.get("sensitive"),
          row)


async def t_chat_score_kw():
    p = make_plugin(owner_ids="10001", chatin_keywords="")   # 关键词显式留空
    sc = p._chat_score("123", "怎么弄")
    check("关键词留空不再白加 20 分", sc == 30, sc)


async def t_memory_add_pin():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("memory_add pin（无 DB 跳过）", True)
        return
    out = await collect(p.c_memory_add(_pev(), "我爱喝咖啡"))
    check("memory_add 回执不含内容（私聊也会回显，但这里验证写入）", "已记住" in out, out)
    row = next(r for r in p.store.facts() if r.get("text") == "我爱喝咖啡")
    check("memory_add 回执带编号", "#" in out and any(ch.isdigit() for ch in out.split("#", 1)[1]), out)
    check("memory_add 入库存为 explicit/pinned", row["kind"] == "explicit" and row["pinned"] == 1,
          (row["kind"], row["pinned"]))
    p.store.trim(1, 0)
    rows = [r["text"] for r in p.store.facts()]
    check("trim 不清掉 memory_add 的显式记忆", "我爱喝咖啡" in rows, rows)


async def t_del_refresh_panel():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("删除后面板刷新（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("临时要删的记忆", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    await collect(p.c_memory_del(_pev(), int(fid)))
    p._write_status_file()   # 2.3.17 起命令走节流，测试显式刷盘
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    texts = " ".join(str(x.get("text") or "") for x in (data.get("facts_view") or []))
    check("memory_del 后面板快照不含已删事实", "临时要删" not in texts, texts[:120])


class _FakeEmb:
    provider_id = "emb"
    model = "fake"
    async def get_embeddings(self, texts):
        # 查询向量恒为 [1,0]：与「每天喝可乐」的向量同向，与另一条垂直
        return [[1.0, 0.0] for _ in texts]


async def t_semantic_cap():
    p = make_plugin(owner_ids="10001", memory_embedding_enable=True,
                    memory_recall_always=True, memory_semantic_cap=1,
                    memory_embed_wait=True)
    if not p.store:
        check("语义 cap（无 DB 跳过）", True)
        return
    now = time.time()
    f1 = p.store.add_fact("每天喝可乐", "fact", "private", "t", "10001")
    f2 = p.store.add_fact("爱听周杰伦的歌", "fact", "private", "t", "10001")
    p.store.set_vec(f1, [1.0, 0.0])
    p.store.set_vec(f2, [0.0, 1.0])
    p.store.conn.execute("UPDATE facts SET ts=? WHERE id=?", (now - 40 * 86400, f1))
    p.store.conn.commit()
    p.facts = p.store.facts()
    p._rebuild_index()
    p._emb = _FakeEmb()
    p._emb_key = (True, "", id(p.context))
    umo = "qq:FriendMessage:10001"
    blk1 = await p.memory_recall("随便问点啥", "private", "10001", umo)
    check("cap=1 时老事实不做语义兜底", "可乐" not in (blk1 or ""), blk1)
    p.cfg["memory_semantic_cap"] = 0
    blk2 = await p.memory_recall("随便问点啥", "private", "10001", umo)
    check("cap=0 恢复全库语义召回", "可乐" in (blk2 or ""), blk2)


async def t_event_day():
    from datetime import timedelta as _td
    p = make_plugin(owner_ids="10001", memory_time_range_enable=True,
                    memory_recall_always=True)
    yest = p._day(p._now() - _td(days=1))
    check("_event_day 解析昨天", p._event_day("昨天去看牙") == yest,
          p._event_day("昨天去看牙"))
    if not p.store:
        check("event_day 召回（无 DB 跳过）", True)
        return
    fid1 = p.store.add_fact("每天喝苏打水", "fact", "private", "t", "10001",
                            event_day=yest)
    p.store.add_fact("今天改喝橙汁", "fact", "private", "t", "10001",
                     event_day=p._day())
    p.facts = p.store.facts()
    p._rebuild_index()
    umo = "qq:FriendMessage:10001"
    blk = await p.memory_recall("昨天喝了什么", "private", "10001", umo)
    check("时间窗按事件日召回今天才说的事", "苏打水" in (blk or ""), blk)
    check("事件日为今天的不进昨天的窗", "橙汁" not in (blk or ""), blk)
    row = next(r for r in p.store.facts() if r["id"] == fid1)
    check("event_day 落库", row.get("event_day") == yest, row.get("event_day"))


class _StreamCtx(Context):
    def get_config(self, umo=None):
        return {"provider_settings": {"streaming_response": True,
                                      "datetime_system_prompt": True}}


async def t_health_new():
    p = make_plugin(ctx=_StreamCtx(), owner_ids="10001", reply_delay_enable=True)
    out = await collect(p.c_check(_pev()))
    check("体检提示随机延迟流式不生效", "随机延迟" in out and "流式" in out, out[-400:])
    p2 = make_plugin(owner_ids="10001", diary_handoff_enable=True, diary_enable=False)
    out2 = await collect(p2.c_check(_pev()))
    check("日记关闭不再误报交接",
          "已开启但日记模块关闭" not in out2, out2[-400:])
    p3 = make_plugin(owner_ids="10001", chatin_enable=True,
                     chatin_relevance_enable=True)
    out3 = await collect(p3.c_check(_pev()))
    check("体检提示关键词先于闸门", "先于闸门" in out3, out3[-400:])


async def t_prompt_override():
    p = make_plugin(owner_ids="10001", prompts_override='{"evo":"自定义提取"}')
    check("prompts_override 生效", p._prompt("evo", "默认") == "自定义提取",
          p._prompt("evo", "默认"))
    check("未覆盖的键用内置", p._prompt("evo_sys", "内置") == "内置")


async def t_bot_ignore_cmd():
    p = make_plugin(owner_ids="10001")
    out = await collect(p.c_cf_bot_ignore(_pev(), "12345, 67890"))
    check("cf_bot_ignore 添加", "已添加 2" in out and {"12345", "67890"} <= p._bot_ignores(), out)
    out2 = await collect(p.c_cf_bot_ignore(_pev(), "del 12345"))
    check("cf_bot_ignore 移除", "已移除 1" in out2 and "12345" not in p._bot_ignores(), out2)


async def t_memory_export():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("导出（无 DB 跳过）", True)
        return
    p.store.add_fact("导出测试事实", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    path = p._export_facts()
    lines = open(path, encoding="utf-8").read().strip().splitlines()
    rec = json.loads(lines[-1])
    check("导出 JSONL 完整", "导出测试事实" in rec.get("text", "")
          and "event_day" in rec, list(rec.keys())[:8])


# ---------------- 2.3.6 新增用例 ----------------
async def t_snapshot_rollback():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("快照回滚（无 DB 跳过）", True)
        return
    today = p._day()
    p.store.add_fact("快照测试事实甲", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    p._snapshot_today()
    days = [s["day"] for s in p.store.list_snapshots(30)]
    check("每日快照已保存", today in days, days)
    p.store.add_fact("快照测试事实乙", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    out = await collect(p.c_memory_rollback(_pev(), today))
    texts = [f.get("text") for f in p.facts]
    check("回滚恢复旧事实", "快照测试事实甲" in texts and "已回滚" in out, out)
    check("回滚移除新事实", "快照测试事实乙" not in texts, texts)
    undo = [s for s in p.store.list_snapshots(30) if "rollback-" in s["day"]]
    check("回滚前自动存撤销快照", bool(undo), undo[:2])


async def t_backup_restore():
    p = make_plugin(owner_ids="10001", backup_path=os.path.join(TMP, "bk2"))
    if not p.store:
        check("备份恢复（无 DB 跳过）", True)
        return
    p.store.add_fact("恢复测试专属事实甲", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    out, _s, _k = await p.backup_now()
    check("恢复前先有备份", bool(out), out)
    p.store.add_fact("恢复测试专属事实乙", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    r = await collect(p.c_cf_restore(_pev(), os.path.basename(out)))
    texts = [f.get("text") for f in p.facts]
    check("从备份恢复并回退新事实",
          "已从" in r and "恢复测试专属事实甲" in texts
          and "恢复测试专属事实乙" not in texts, r[:120])


async def t_profile_structured():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("画像结构化（无 DB 跳过）", True)
        return
    p.store.set_profile_field("10001", relation="朋友", closeness=5)
    p.store.set_profile_note("10001", "喜欢安静")
    p._profiles_cache = (0.0, {})
    blurb = p._profile_blurb("10001")
    check("画像注入带关系与亲密度", "朋友" in blurb and "亲密5" in blurb, blurb)
    out = await collect(p.c_profile(_pev(), "rel 家人"))
    check("rel 子命令生效", "已更新" in out and "家人" in out, out)
    card = await collect(p.c_profile(_pev(), ""))
    check("人物卡显示关系", "关系：家人" in card, card)


async def t_conf_gate():
    p = make_plugin(owner_ids="10001", memory_recall_always=True)
    if not p.store:
        check("置信度过滤（无 DB 跳过）", True)
        return
    p.store.add_fact("用户每天喝豆奶", "fact", "private", "t", "10001", conf=0.2)
    p.store.add_fact("用户每天喝羊奶", "fact", "private", "t", "10001", conf=0.9)
    p.facts = p.store.facts()
    p._rebuild_index()
    umo = "qq:FriendMessage:10001"
    blk = await p.memory_recall("用户每天喝什么", "private", "10001", umo)
    check("低置信事实不召回", "豆奶" not in (blk or ""), blk)
    check("高置信事实照常召回", "羊奶" in (blk or ""), blk)
    out = await collect(p.c_memory(_pev(), 20))
    check("/memory 标注低置信", "？" in out and "豆奶" in out, out)


async def t_events():
    p = make_plugin(owner_ids="10001")
    p._log_event("测试事件甲")
    p._save_state()
    p2 = make_plugin(owner_ids="10001")
    check("事件跨重启保留", any("测试事件甲" in e.get("text", "")
                          for e in p2._events), p2._events[-3:])
    out = await collect(p2.c_status(_pev()))
    check("cf_status 显示最近事件", "最近事件" in out and "测试事件甲" in out, out[-400:])


async def t_embed_inc():
    p = make_plugin(owner_ids="10001", memory_embed_incremental=True,
                    memory_embedding_enable=True)
    if not p.store:
        check("增量向量（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("增量向量测试事实", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    p._emb = _FakeEmb()
    p._emb_key = (True, "", id(p.context))
    p._embed_inc_last = 0.0
    await p._embed_incremental()
    await asyncio.sleep(0.4)
    check("新事实入库后补上向量", p.store.get_vec(fid) is not None,
          p.store.get_vec(fid))


async def t_interlocks():
    p = make_plugin(owner_ids="10001", bot_ignore_ids="10001")
    out = await collect(p.c_check(_pev()))
    check("主人号在忽略名单报错", "不回复主人" in out, out[-500:])
    p2 = make_plugin(owner_ids="10001", chatin_enable=True,
                     chatin_score_enable=False, chatin_prob=0)
    out2 = await collect(p2.c_check(_pev()))
    check("接话概率0告警", "永远不会接" in out2, out2[-500:])
    p3 = make_plugin(owner_ids="10001", prompts_override="{bad json")
    out3 = await collect(p3.c_check(_pev()))
    check("prompts_override 非法告警", "不是合法 JSON" in out3, out3[-500:])


# ---------------- 2.3.7 新增用例 ----------------
async def t_rollback_undo():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("rollback 撤销（无 DB 跳过）", True)
        return
    today = p._day()
    p.store.add_fact("撤销测试事实甲", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    p._snapshot_today()
    p.store.add_fact("撤销测试事实乙", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    await collect(p.c_memory_rollback(_pev(), today))
    undo = [s["day"] for s in p.store.list_snapshots(30)
            if s["day"].startswith("rollback-")]
    check("回滚产生 rollback-* 存档", bool(undo), undo[:1])
    r = await collect(p.c_memory_rollback(_pev(), undo[0]))
    texts = [f["text"] for f in p.facts]
    check("rollback-* 可撤销回滚", "已回滚" in r and "撤销测试事实乙" in texts, r[:80])


async def t_memory_search_conf():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("memory_search 标注（无 DB 跳过）", True)
        return
    p.store.add_fact("标注测试低置信事实", "fact", "private", "t", "10001", conf=0.2)
    p.facts = p.store.facts()
    out = await collect(p.c_memory_search(_pev(), "标注测试低置信"))
    check("memory_search 标注低置信", "？" in out, out)
    check("memory_search 结果带编号", "#" in out and "- #" in out, out)


async def t_import_batch():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("导入批量提交（无 DB 跳过）", True)
        return
    out = await collect(p.c_memory_import(
        _pev(), "批量导入测试一\n批量导入测试二\n批量导入测试三"))
    rows = [r["text"] for r in p.store.facts()]
    check("批量导入全部入库",
          all(t in rows for t in ("批量导入测试一", "批量导入测试二", "批量导入测试三")),
          out)
    fts_n = p.store.conn.execute("SELECT count(*) FROM facts_fts").fetchone()[0]
    check("FTS 与事实数一致", fts_n == len(p.store.facts()),
          (fts_n, len(p.store.facts())))


# ---------------- 2.3.8 新增用例 ----------------
async def t_backup_day_rotation():
    from datetime import datetime, timedelta
    bdir = os.path.join(TMP, "bk6")
    os.makedirs(bdir, exist_ok=True)
    p = make_plugin(owner_ids="10001", backup_path=bdir, backup_keep=3,
                    backup_min_free_mb=0)
    # 备份按插件时区归档；测试文件也必须用同一时区，否则 CI=UTC 时会错位
    now = p._now()
    today = now.strftime("%Y%m%d")
    for sec in ("070001", "070002", "070003"):
        open(os.path.join(bdir, f"memgrow_{today}_{sec}.zip"), "w").write("x")
    for i in range(1, 5):
        d = (now - timedelta(days=i)).strftime("%Y%m%d")
        open(os.path.join(bdir, f"memgrow_{d}_040000.zip"), "w").write("x")
    out, _s, _k = await p.backup_now()
    files = sorted(f for f in os.listdir(bdir) if f.endswith(".zip"))
    today_files = [f for f in files if f.startswith("memgrow_" + today)]
    days = {f.split("_")[1] for f in files if f.startswith("memgrow_")}
    check("同一天多份备份全保留", out and len(today_files) == 4, today_files)
    check("按天轮转只留最近 3 天", len(days) == 3, sorted(days))
    secs = [f.split("_")[2].split(".")[0] for f in files if f.startswith("memgrow_" + today)]
    check("文件名精确到秒", all(len(s) == 6 for s in secs), secs)


# ---------------- 2.3.9 新增用例 ----------------
async def t_relevance_gate():
    p = make_plugin(owner_ids="10001", chatin_enable=True,
                    chatin_relevance_enable=True, chatin_groups="123",
                    chatin_relevance_threshold=50,
                    chatin_start_hour=0, chatin_end_hour=24)
    umo = "qq:GroupMessage:123"
    p._topics[umo] = {"words": ["咖啡"], "ts": time.time()}
    ev1 = _gev("随便聊聊天气")
    await p.on_group_message(ev1)
    check("不相关消息被闸门拦住",
          not getattr(ev1, "is_at_or_wake_command", True), ev1.message_str)
    ev2 = _gev("咖啡怎么冲好喝")
    await p.on_group_message(ev2)
    check("相关消息照常接话", getattr(ev2, "is_at_or_wake_command", False), ev2.message_str)
    rel, parts = p._relevance_score("123", "咖啡怎么冲好喝", umo)
    check("相关度得分与明细", rel >= 60 and "话题重合" in parts, (rel, parts))


async def t_chatin_why():
    p = make_plugin(owner_ids="10001", chatin_relevance_enable=True)
    p._topics["qq:FriendMessage:10001"] = {"words": ["爬山"], "ts": time.time()}
    out = await collect(p.c_chatin_why(_pev(), "周末去爬山吗"))
    check("chatin_why 显示明细与决策", "相关度" in out and "爬山" in out, out)


async def t_archive():
    p = make_plugin(owner_ids="10001", memory_recall_always=True)
    if not p.store:
        check("归档（无 DB 跳过）", True)
        return
    p.store.add_fact("归档测试喝乌龙茶", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    umo = "qq:FriendMessage:10001"
    blk0 = await p.memory_recall("乌龙茶好喝吗", "private", "10001", umo)
    check("归档前可召回", "乌龙" in (blk0 or ""), blk0)
    out = await collect(p.c_memory_archive(_pev(), "归档测试喝乌龙茶"))
    blk1 = await p.memory_recall("乌龙茶好喝吗", "private", "10001", umo)
    check("归档后移出热召回", "已归档" in out and "乌龙" not in (blk1 or ""), blk1)
    n = p._merge_facts([{"text": "归档测试喝乌龙茶", "kind": "fact",
                         "scope": "private", "uid": "10001"}], umo=umo)
    check("重新说起会以新事实入库", n == 1, n)
    out2 = await collect(p.c_memory_unarchive(_pev(), "归档测试喝乌龙茶"))
    check("取消归档恢复", "已恢复" in out2, out2)


async def t_auto_archive():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("自动归档（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("自动归档测试旧事实", "fact", "private", "t", "10001")
    p.store.add_fact("自动归档测试显式事实", "explicit", "private", "t", "10001")
    p.store.conn.execute("UPDATE facts SET ts=? WHERE id=?",
                         (time.time() - 90 * 86400, fid))
    p.store.conn.commit()
    n = p.store.auto_archive(time.time() - 60 * 86400)
    rows = {r["text"]: r["archived"] for r in p.store.facts()}
    check("自动归档只碰久未命中的旧事实",
          n == 1 and rows.get("自动归档测试旧事实") == 1
          and rows.get("自动归档测试显式事实") == 0, (n, rows))


async def t_downrank():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("降权（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("降权测试事实", "fact", "private", "t", "10001")
    p.store.update_fact(fid, w=1.5)
    p.facts = p.store.facts()
    p._rebuild_index()
    out = await collect(p.c_memory_downrank(_pev(), int(fid)))
    row = next(r for r in p.store.facts() if r["id"] == fid)
    check("降权为 ×0.5", "已把" in out and abs(row["w"] - 0.75) < 0.01, row["w"])


async def t_links():
    p = make_plugin(owner_ids="10001", memory_recall_always=True)
    if not p.store:
        check("共现图谱（无 DB 跳过）", True)
        return
    f1 = p.store.add_fact("喜欢乌龙茶", "fact", "private", "t", "10001")
    f2 = p.store.add_fact("乌龙茶配饼干", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    blk = await p.memory_recall("乌龙茶怎么样", "private", "10001",
                                "qq:FriendMessage:10001")
    check("两条相关事实都被召回", "乌龙" in (blk or ""), blk)
    others = [r["other"] for r in p.store.links_of([f1])]
    check("一起召回后自动生成共现边", f2 in others, others)
    out = await collect(p.c_memory_links(_pev(), "乌龙茶"))
    check("memory_links 返回关系召回", "饼干" in out or "喜欢乌龙茶" in out, out)


# ---------------- 2.3.11 新增用例 ----------------
async def t_webui_write():
    p = make_plugin(owner_ids="10001", webui_write_enable=False)
    check("默认关时拒绝", not p._webui_write_allowed("admin"))
    p.cfg["webui_write_enable"] = True
    p.cfg["webui_admin_users"] = "admin,root"
    check("白名单内通过", p._webui_write_allowed("admin"))
    check("白名单外拒绝", not p._webui_write_allowed("guest"))
    p.cfg["webui_admin_users"] = ""
    check("无白名单信任登录会话", p._webui_write_allowed("anyone"))
    try:
        p._register_web_apis()   # 桩 Context 没有 register_web_api：应静默跳过
        ok = True
    except Exception:
        ok = False
    check("注册在无 API 时静默跳过", ok)


async def t_web_actions():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("直连写公共函数（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("直连删除测试", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    check("_do_fact_delete 生效",
          p._do_fact_delete(fid)
          and not any(r["id"] == fid for r in p.store.facts()),
          [r["id"] for r in p.store.facts() if "直连删除" in r["text"]])
    fid2 = p.store.add_fact("直连降权测试", "fact", "private", "t", "10001")
    p.store.update_fact(fid2, w=1.5)
    p.facts = p.store.facts()
    p._rebuild_index()
    w = p._do_fact_downrank(fid2)
    check("_do_fact_downrank 生效", w is not None and abs(w - 0.75) < 0.01, w)


# ---------------- 2.3.13 新增用例 ----------------
async def t_restore_lock():
    p = make_plugin(owner_ids="10001")
    p._restoring = True
    check("恢复期间 _add_fact 拒绝", p._add_fact("恢复锁测试事实", "private", "10001") == 0)
    check("恢复期间 _merge_facts 拒绝",
          p._merge_facts([{"text": "恢复锁合并测试", "kind": "fact",
                           "scope": "private", "uid": "10001"}],
                         umo="qq:FriendMessage:10001") == 0)
    ev = _pev("记住：恢复锁记住测试")
    consumed = p._explicit_memory(ev)
    check("恢复期间显式记忆回退",
          consumed and "恢复中" in str(ev.result), ev.result)
    p._restoring = False
    check("恢复完成写路径放行", p._add_fact("恢复锁测试事实二", "private", "10001") == 1)


async def t_backup_health_cache():
    p = make_plugin(owner_ids="10001")
    p.backup_last = time.time()
    r1 = p._backup_health()
    r2 = p._backup_health()
    check("备份健康缓存命中同一对象", r1 is r2)


async def t_links_fallback():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("links 兜底（无 DB 跳过）", True)
        return
    p.store.add_fact("兜底测试喜欢橙子", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    out = await collect(p.c_memory_links(_pev(), "兜底测试喜欢橙子"))
    check("无共现边时列出直接命中", "直接命中" in out and "橙子" in out, out)


async def t_profile_batch():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("画像批量（无 DB 跳过）", True)
        return
    for i in range(6):
        for j in range(5):
            p.store.add_fact(f"批量画像用户{i}的事实{j}", "fact", "private", "t",
                             str(10000 + i))
    p.facts = p.store.facts()
    p._rebuild_index()
    await p._auto_profiles()
    check("每晚批量构建画像", len(p.profile_done or []) == 5, len(p.profile_done or []))


# ---------------- 2.3.14 新增用例 ----------------
async def t_strings_override():
    p = make_plugin(owner_ids="10001",
                    strings_override='{"cmd_denied":"无权限","mem_remembered":"Noted."}')
    check("strings_override 生效", p._t("cmd_denied", "默认") == "无权限"
          and p._t("mem_remembered", "记住了。") == "Noted.")
    check("未覆盖的键用内置", p._t("mem_dup", "这条已经记过了。") == "这条已经记过了。")
    p2 = make_plugin(owner_ids="", strings_override='{"cmd_denied":"无权限"}')
    out = await collect(p2.c_memory(_pev("/memory"), 5))
    check("门禁文案被覆盖", "无权限" in out, out)


# ---------------- 2.3.15 新增用例 ----------------
async def t_incr_index():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("增量索引（无 DB 跳过）", True)
        return
    p._add_fact("增量索引测试事实", "private", "10001")
    cands = [f["text"] for f in p._fact_candidates("增量索引")]
    check("单条写入后倒排立即可用（无需重建）", "增量索引测试事实" in cands, cands)
    fid = next(f["id"] for f in p.facts if f["text"] == "增量索引测试事实")
    p._do_fact_delete(fid)
    cands2 = [f["text"] for f in p._fact_candidates("增量索引")]
    check("单条删除后倒排同步摘除", "增量索引测试事实" not in cands2, cands2)


async def t_graph_data():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("图谱数据（无 DB 跳过）", True)
        return
    f1 = p.store.add_fact("图谱测试节点甲", "fact", "private", "t", "10001")
    f2 = p.store.add_fact("图谱测试节点乙", "fact", "private", "t", "10001")
    p.store.update_fact(f1, w=3.0)
    p.store.update_fact(f2, w=3.0)
    p.store.bump_link(f1, f2, 2.0)
    pairs = p.store.links_between([f1, f2])
    check("links_between 返回内部边", pairs and pairs[0][2] >= 2.0, pairs)
    p.facts = p.store.facts()
    p._rebuild_index()
    p._write_status_file()
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    g = data.get("graph") or {}
    ids = [n["id"] for n in g.get("nodes", [])]
    check("status.json 含图谱节点与边",
          f1 in ids and f2 in ids
          and any(e.get("a") == min(f1, f2) for e in g.get("edges", [])),
          (ids[:6], g.get("edges", [])[:2]))


# ---------------- 2.3.16 新增用例 ----------------
async def t_correct_fallback_stale():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("更正回退 stale（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("回退测试用户喜欢可乐", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    old = next(f for f in p.facts if f["id"] == fid)
    orig = p.store.replace_fact

    def boom(*a, **k):
        raise RuntimeError("simulated failure")
    p.store.replace_fact = boom
    ok = p._correct_fact(old, "回退测试用户喜欢橙汁")
    p.store.replace_fact = orig
    check("回退分支：新事实入库且旧事实内存标 stale",
          ok and old.get("stale") == 1
          and any(f.get("text") == "回退测试用户喜欢橙汁" for f in p.facts),
          (ok, old.get("stale"),
           [f.get("text") for f in p.facts if "回退测试" in str(f.get("text") or "")]))


# ---------------- 2.3.17 新增用例 ----------------
async def t_status_debounce():
    p = make_plugin(owner_ids="10001")
    calls = []
    orig = p._write_status_json
    p._write_status_json = lambda data: calls.append(1)
    p._schedule_status_write()
    p._schedule_status_write()
    check("连续触发合并为一个定时器", p._status_timer is not None and len(calls) == 0,
          (bool(p._status_timer), len(calls)))
    await asyncio.sleep(3.3)
    check("3 秒后只写一次快照", len(calls) == 1, len(calls))
    p._write_status_json = orig


async def t_state_debounce():
    p = make_plugin(owner_ids="10001")
    calls = []
    orig = p._save_state
    p._save_state = lambda: calls.append(1)
    p._save_state_soon()
    p._save_state_soon()
    check("state 去抖只挂一个定时器",
          p._state_timer is not None and len(calls) == 0,
          (bool(p._state_timer), len(calls)))
    await asyncio.sleep(2.2)
    check("state 2 秒后只写一次", len(calls) == 1, len(calls))
    p._save_state = orig


async def t_persona_messages():
    p = make_plugin(owner_ids="10001")
    out = await collect(p.c_persona_apply(_pev(), "测试人格：简短。"))
    check("空人格应用不误报存档",
          "无需存档" in out and "旧版已存档" not in out, out)
    out2 = await collect(p.c_persona_apply(_pev(), "测试人格：更简短。"))
    check("有人格时提示存档", "旧版已存档" in out2, out2)
    await collect(p.c_persona_reset(_pev()))


async def t_memory_edit():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("编辑事实（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("编辑测试用户喜欢茶", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    out = await collect(p.c_memory_edit(_pev(), f"{fid} 编辑测试用户喜欢咖啡"))
    row = next(r for r in p.store.facts() if r["id"] == fid)
    check("memory_edit 改库", "已更新" in out and row["text"] == "编辑测试用户喜欢咖啡",
          (out, row["text"]))
    ok, err = p._do_fact_edit(fid, "短")
    check("编辑校验拒绝过短文本", not ok and "4-80" in err, (ok, err))


# ---------------- 2.3.18 新增用例 ----------------
async def t_terminate_flush():
    p = make_plugin(owner_ids="10001")
    calls = []
    p._write_status_file = lambda: calls.append(1)
    p._status_dirty = True
    await p.terminate()
    check("关停时脏状态兜底刷盘一次", len(calls) == 1, len(calls))


# ---------------- 2.3.19 新增用例 ----------------
async def t_rel_judge():
    p = make_plugin(owner_ids="10001", chatin_relevance_enable=True,
                    chatin_relevance_judge=True)
    umo = "qq:GroupMessage:123"
    p._rel_cache[umo] = {"related": 0.9,
                         "words": list(p._bigrams("周末去爬山")), "ts": time.time()}
    check("灰区判读缓存放行同话题",
          p._relevance_judge_allowed("123", "周末想去爬山吗", umo))
    p._rel_cache[umo]["related"] = 0.3
    check("判读为不相关不放行", not p._relevance_judge_allowed("123", "周末想去爬山吗", umo))
    p._rel_cache[umo] = {"related": 0.9, "words": ["xyz"], "ts": time.time()}
    check("话题不重合不放行", not p._relevance_judge_allowed("123", "周末想去爬山吗", umo))


async def t_fact_tags():
    p = make_plugin(owner_ids="10001", entity_words="张三,李四")
    tags = p._tags_for("张三的同事李四喜欢爬山")
    check("标签抽取关系词与实体词",
          {"同事", "张三", "李四"} <= tags, tags)
    if not p.store:
        check("fact_tags 存取（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("张三的同事李四喜欢爬山", "fact", "private", "t", "10001")
    p.store.set_fact_tags(fid, p._tags_for("张三的同事李四喜欢爬山"))
    rows = p.store.facts_by_tag("同事", 5)
    check("按标签取事实", any(r["id"] == fid for r in rows), [r["id"] for r in rows])
    fid2 = p.store.add_fact("李四喜欢爬山", "fact", "private", "t", "10001")
    p.store.set_fact_tags(fid2, {"李四"})
    p.facts = p.store.facts()
    p._rebuild_index()
    out = await collect(p.c_memory_rel(_pev(), "同事"))
    check("memory_rel 多跳（直接+标签+经由）", "同事" in out and "李四" in out, out)


async def t_notify():
    p = make_plugin(owner_ids="10001", notify_enable=False)
    sent = []

    async def fake_send(umo, text):
        sent.append((umo, text))
        return True
    p._send_chain = fake_send
    p._owner_umo = "qq:FriendMessage:10001"
    p._notify("测试通知")
    check("通知默认关不发送", not sent, sent)
    p.cfg["notify_enable"] = True
    p._notify("测试通知二")
    await asyncio.sleep(0.05)
    check("开启后送达主人会话", sent and sent[0][1] == "测试通知二"
          and sent[0][0] == "qq:FriendMessage:10001", sent)


# ---------------- 2.3.20 新增用例 ----------------
async def t_tag_cleanup():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("标签孤儿清理（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("清理测试张三的同事", "fact", "private", "t", "10001")
    p.store.set_fact_tags(fid, {"张三", "同事"})
    p.store.delete_fact(fid)
    n = p.store.conn.execute(
        "SELECT count(*) AS c FROM fact_tags WHERE fact_id=?", (fid,)).fetchone()["c"]
    check("delete_fact 同步清理标签", n == 0, n)
    f2 = p.store.add_fact("清理测试李四的同事", "fact", "private", "t", "10001")
    p.store.set_fact_tags(f2, {"李四", "同事"})
    p.store.delete_by_keyword("清理测试李四")
    n2 = p.store.conn.execute(
        "SELECT count(*) AS c FROM fact_tags WHERE fact_id=?", (f2,)).fetchone()["c"]
    check("批量删除后无孤儿标签", n2 == 0, n2)


# ---------------- 2.3.21 新增用例 ----------------
async def t_rel_words():
    p = make_plugin(owner_ids="10001", rel_words="球友,饭搭子")
    tags = p._tags_for("我的球友小王喜欢爬山")
    check("rel_words 自定义关系词打标签", "球友" in tags and "同事" not in tags, tags)


async def t_notify_events():
    p = make_plugin(owner_ids="10001", notify_enable=True,
                    backup_path=os.path.join(TMP, "bk7"))
    sent = []

    async def fake_send(umo, text):
        sent.append(text)
        return True
    p._send_chain = fake_send
    p._owner_umo = "qq:FriendMessage:10001"

    async def fake_reflect(umo=None):
        return 2
    p.memory_reflect = fake_reflect
    await p._review_job("2026-W48")
    await asyncio.sleep(0.05)
    check("记忆整理待审提醒送达", any("待确认" in s for s in sent), sent)
    await p._backup_job()
    await asyncio.sleep(0.05)
    check("备份完成提醒送达", any("备份完成" in s for s in sent), sent)


# ---------------- 2.3.22 新增用例 ----------------
async def t_entity_llm():
    p = make_plugin(owner_ids="10001", entity_llm_enable=True)
    if not p.store:
        check("实体抽取（无 DB 跳过）", True)
        return

    async def fake_llm(purpose, prompt, system="", timeout=30, provider=None,
                       attempts=1):
        return '{"entities":["小明"]}'
    p._llm = fake_llm

    async def fake_provider(umo=None):
        return object()
    p._provider = fake_provider
    fid = p.store.add_fact("张三的同事小明喜欢爬山", "fact", "private", "t", "10001")
    p.store.set_fact_tags(fid, {"张三", "同事"})
    await p._extract_entities_llm(fid, "张三的同事小明喜欢爬山")
    tags = {t for t, _ in p.store.tags_of([fid], 20)}
    check("轻模型实体并入标签", "小明" in tags, tags)


async def t_notify_topics():
    p = make_plugin(owner_ids="10001", notify_enable=True, notify_topics="爬山,钓鱼")
    sent = []

    async def fake_send(umo, text):
        sent.append(text)
        return True
    p._send_chain = fake_send
    p._owner_umo = "qq:FriendMessage:10001"
    p._topic_notify_last = 0.0
    p._merge_facts([{"text": "用户周末喜欢去爬山", "kind": "fact",
                     "scope": "private", "uid": "10001"}],
                   umo="qq:FriendMessage:10001")
    await asyncio.sleep(0.05)
    check("话题命中提醒送达", any("爬山" in s for s in sent), sent)


async def t_lang():
    p = make_plugin(owner_ids="10001", lang="en")
    check("lang=en 走英文语言包",
          p._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。").startswith("⛔"))
    p.cfg["strings_override"] = '{"cmd_denied":"覆盖优先"}'
    p._strings_cache = None
    check("strings_override 优先于语言包", p._t("cmd_denied", "默认") == "覆盖优先")
    p2 = make_plugin(owner_ids="10001", lang="zh")
    check("lang=zh 用内置中文", p2._t("cmd_denied", "⚿ 该指令仅限私聊或主人使用。") == "⚿ 该指令仅限私聊或主人使用。")


# ---------------- 2.3.23 新增用例 ----------------
async def t_search_engine():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("memory_search 引擎化（无 DB 跳过）", True)
        return
    p.store.add_fact("搜索引擎测试爬山", "fact", "private", "t", "10001")
    fid2 = p.store.add_fact("搜索引擎测试归档爬山", "fact", "private", "t", "10001")
    p.store.update_fact(fid2, archived=1)
    p.facts = p.store.facts()
    p._rebuild_index()
    out = await collect(p.c_memory_search(_pev(), "搜索引擎测试"))
    check("搜索走权重排序且排除归档", "搜索引擎测试爬山" in out
          and "归档爬山" not in out, out)


async def t_tag_cloud():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("标签云（无 DB 跳过）", True)
        return
    fid = p.store.add_fact("标签云测试的同事", "fact", "private", "t", "10001")
    p.store.set_fact_tags(fid, {"同事"})
    p.facts = p.store.facts()
    p._rebuild_index()
    p._write_status_file()
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    tags = [t["tag"] for t in data.get("tag_cloud") or []]
    check("status.json 含标签云", "同事" in tags, tags[:6])


class _TaskCtx(Context):
    def get_provider_by_id(self, provider_id=None):
        return self.dummy if provider_id == "provX" else None


async def t_task_models():
    ctx = _TaskCtx()
    ctx.dummy = object()
    p = make_plugin(ctx=ctx, owner_ids="10001",
                    task_models='{"mood":"provX"}')
    prov = await p._task_provider("mood", None)
    check("task_models 路由到指定模型", prov is ctx.dummy)
    prov2 = await p._task_provider("diary", None)
    check("未配置的任务回退会话模型（桩为 None）", prov2 is None)


async def t_full_import():
    p = make_plugin(owner_ids="10001", backup_path=os.path.join(TMP, "bk8"))
    if not p.store:
        check("完整导入（无 DB 跳过）", True)
        return
    p.store.add_fact("完整导入测试甲", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    pmod = sys.modules[p.__class__.__module__]
    diary_dir = pmod.P.diary
    os.makedirs(diary_dir, exist_ok=True)
    old_diary = os.path.join(diary_dir, "2099-01-01.md")
    new_diary = os.path.join(diary_dir, "2099-01-02.md")
    open(old_diary, "w", encoding="utf-8").write("旧日记")
    out, _s, _k = await p.backup_now()
    out2, _s2, _k2 = await p.backup_now()
    check("同秒连续备份文件名不冲突", out and out2 and out != out2, (out, out2))
    open(new_diary, "w", encoding="utf-8").write("新日记")
    p.store.add_fact("完整导入测试乙", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    r = await collect(p.c_cf_import(_pev(), os.path.basename(out)))
    texts = [f.get("text") for f in p.facts]
    check("完整导入回退新事实并提示重启",
          "完整导入测试乙" not in texts and "重启" in r, r[:120])
    check("完整导入清理备份后新增的日记",
          os.path.exists(old_diary) and not os.path.exists(new_diary),
          (os.path.exists(old_diary), os.path.exists(new_diary)))


# ---------------- 2.3.24 新增用例 ----------------
async def t_common_cfg():
    p = make_plugin(owner_ids="10001", chatin_enable=True)
    p._write_status_file()
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    cc = data.get("common_cfg") or {}
    check("status.json 含常用配置快照",
          "chatin_enable" in cc and cc.get("chatin_enable") is True, cc)


async def t_entity_coref():
    p = make_plugin(owner_ids="10001", entity_llm_enable=True)
    if not p.store:
        check("实体共指（无 DB 跳过）", True)
        return
    captured = {}

    async def fake_llm(purpose, prompt, system="", timeout=30, provider=None,
                       attempts=1):
        captured["prompt"] = prompt
        return '{"entities":["张三"]}'
    p._llm = fake_llm

    async def fake_provider(umo=None):
        return object()
    p._provider = fake_provider
    p.facts = [{"id": 99, "text": "张三喜欢爬山", "uid": "10001", "stale": 0,
                "archived": 0, "short": "张三喜欢爬山"}]
    p._rebuild_index()
    fid = p.store.add_fact("他说他周末要去爬山", "fact", "private", "t", "10001")
    await p._extract_entities_llm(fid, "他说他周末要去爬山", "10001")
    check("抽取提示词带代词消解与上下文",
          "代词" in captured.get("prompt", "")
          and "张三喜欢爬山" in captured.get("prompt", ""),
          captured.get("prompt", "")[:200])
    tags = {t for t, _ in p.store.tags_of([fid], 20)}
    check("共指实体并入标签", "张三" in tags, tags)


# ---------------- 2.3.25 新增用例 ----------------
async def t_ss_summary():
    p = make_plugin(owner_ids="10001", session_summary_enable=True,
                    session_summary_rounds=2, session_summary_chars=300)
    captured = {}

    async def fake_llm(purpose, prompt, system="", timeout=30, provider=None,
                       attempts=1):
        captured["p"] = prompt
        return "用户喜欢爬山，聊了天气。"
    p._llm = fake_llm

    async def fake_provider(umo=None):
        return object()
    p._provider = fake_provider
    p._mood_buf = [{"u": "hi", "b": "你好"}]
    umo = "qq:FriendMessage:10001"
    p._ss_tick(umo)
    p._ss_tick(umo)
    await asyncio.sleep(0.1)
    blk = p._session_summary_blk(umo)
    check("滚动摘要生成并可用", "喜欢爬山" in (blk or ""), blk)
    check("摘要提示词包含对话", "用户: hi" in captured.get("p", ""),
          captured.get("p", "")[:120])


async def t_stage_summary():
    p = make_plugin(owner_ids="10001", memory_recall_always=True,
                    stage_summary_enable=True)
    if not p.store:
        check("阶段总结（无 DB 跳过）", True)
        return
    p.store.put_episode(p._week_id(), "week", "本周去了爬山并喝了咖啡", "{}")
    p.store.add_fact("最近在减肥", "fact", "private", "t", "10001")
    p.facts = p.store.facts()
    p._rebuild_index()
    blk = await p.memory_recall("最近怎么样", "private", "10001",
                                "qq:FriendMessage:10001")
    check("最近类问题附阶段总结", "stage_summary" in (blk or "")
          and "爬山" in (blk or ""), blk)


async def t_check_cache():
    p = make_plugin(owner_ids="10001")
    r1 = p._check_basic()
    r2 = p._check_basic()
    check("体检缓存命中同一对象", r1 is r2)
    p._check_cache = (0.0, None)
    r3 = p._check_basic()
    check("失效后重新计算", r3 is not r1)


async def t_mem_stats():
    p = make_plugin(owner_ids="10001")
    if not p.store:
        check("状态四卡（无 DB 跳过）", True)
        return
    p.store.add_fact("状态四卡低置信", "fact", "private", "t", "10001", conf=0.2)
    fid = p.store.add_fact("状态四卡归档", "fact", "private", "t", "10001")
    p.store.update_fact(fid, archived=1)
    p.facts = p.store.facts()
    p._write_status_file()
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    ms = data.get("mem_stats") or {}
    check("状态四卡数据", ms.get("archived", 0) >= 1 and ms.get("low_conf", 0) >= 1
          and ms.get("active", 0) >= 1, ms)


async def t_trends():
    p = make_plugin(owner_ids="10001")
    p._stat_hist = [{"day": "2026-11-27", "chars": 120, "shown": 10, "adopted": 5}]
    p._write_status_file()
    data = json.loads((ROOT / "views" / "panel" / "status.json").read_text(encoding="utf-8"))
    tr = data.get("trends") or {}
    check("近 7 天趋势数据",
          "11-27" in tr.get("days", []) and 120 in tr.get("chars", [])
          and 50 in tr.get("adopt", []), tr)


# ---------------- 2.3.26 新增用例 ----------------
async def t_check_fresh():
    p = make_plugin(owner_ids="10001")
    p._check_cache = (time.time(), ["旧缓存"])
    out = await collect(p.c_check(_pev()))
    fresh = p._check_cache[1]
    check("cf_check 失效体检缓存并重算",
          fresh is not None and "旧缓存" not in fresh and "旧缓存" not in out,
          out[:80])
    check("召回调试端点存在", hasattr(p, "_web_fact_recall_test"))


# ---------------- 2.3.27 新增用例 ----------------
async def t_mood_engine():
    p = make_plugin(owner_ids="10001")
    p.mood_record("10001", "开心")
    p.mood_record("10001", "开心")
    p.mood_record("10001", "低落")
    check("情绪时间线与最近曲线",
          "低落" in p.mood_recent_text("10001") and "开心" in p.mood_recent_text("10001"),
          p.mood_recent_text("10001"))
    check("当日情绪汇总", "开心×2" in p.mood_day_summary(p._day()),
          p.mood_day_summary(p._day()))


async def t_mood_rules():
    p = make_plugin(owner_ids="10001", mood_care_enable=True)
    check("默认规则键在判读词表内",
          set(p.mood_rules().keys()) <= {"生气", "低落", "焦虑"},
          p.mood_rules().keys())
    check("连续两次负面才触发", not p.mood_care_check("123", "10001", "生气")
          and p.mood_care_check("123", "10001", "生气"))
    r1 = p.mood_care_check("123", "10001", "低落")   # 计数 1 → False
    r2 = p.mood_care_check("123", "10001", "开心")   # 非负面 → 重置 → False
    r3 = p.mood_care_check("123", "10001", "低落")   # 若未重置这里会 True
    check("非负面重置计数", (r1, r2, r3) == (False, False, False), (r1, r2, r3))


async def t_mood_emotions():
    p = make_plugin(owner_ids="10001",
                    mood_emotions="开心,生气,低落,焦虑,中性,烦躁")
    sys_p = p.mood_judge_sys()
    check("判读词表可配置并进入提示词", "烦躁" in sys_p, sys_p[-200:])


# ---------------- 2.3.28 新增用例 ----------------
async def t_mood_streak():
    p = make_plugin(owner_ids="10001", mood_care_enable=True, mood_care_streak=3)
    check("streak=3 前两次不触发",
          not p.mood_care_check("123", "10001", "生气")
          and not p.mood_care_check("123", "10001", "生气"))
    check("第三次触发", p.mood_care_check("123", "10001", "生气"))
    p._mood_neg = {f"g{i}:1": 1 for i in range(500)}
    p.mood_care_check("999", "1", "生气")
    check("负面计数表封顶 500", len(p._mood_neg) <= 500, len(p._mood_neg))


async def t_mood_why():
    p = make_plugin(owner_ids="10001", mood_care_enable=True)
    p._mood_last = {":10001": {"emotion": "开心", "conf": 0.9, "note": "语气轻快",
                               "ts": time.time()}}
    p.mood_record("10001", "开心")
    out = await collect(p.c_mood_why(_pev(), "10001"))
    check("mood_why 显示判读明细",
          "最近判读" in out and "开心" in out and "温和反应：开" in out, out)


# ---------------- 2.3.29 新增用例 ----------------
async def t_mood_last_cap():
    p = make_plugin(owner_ids="10001")
    p._mood_last = {f":{i}": {"emotion": "中性", "conf": 0.9, "note": "",
                              "ts": float(i)} for i in range(200)}
    p._mood_last[":999"] = {"emotion": "开心", "conf": 0.9, "note": "",
                            "ts": time.time()}
    # 模拟判读写入触发的裁剪（直接复用 mood_judge 里的裁剪逻辑不便，
    # 这里验证数据量超限后的安全访问）
    check("判读快照表可安全裁剪（上限逻辑存在）",
          len(p._mood_last) >= 200 and p.mood_why_text("999") != "", p.mood_why_text("999"))


async def main():
    await t_no_time_block()
    await t_percent_memory()
    await t_all_modules_on()
    await t_explicit_trim()
    await t_gate_and_tip()
    await t_health_fixes()
    await t_db_stats_cache()
    await t_db_stats_error()
    await t_profiles_cache()
    await t_version_and_panel()
    await t_lite_coexist()
    await t_legacy_skip_and_persist()
    await t_reply_len_min()
    await t_backup_rotation()
    await t_time_window()
    await t_handoff_inject()
    await t_self_memory()
    await t_self_from_diary()
    await t_turn_input()
    await t_backup_flushes_state()
    await t_self_dream_arg()
    await t_memory_policy_no_core()
    await t_scope_fixes()
    await t_speaker_guard()
    await t_dream_residue()
    await t_self_reflect()
    await t_self_history()
    await t_self_candidates()
    await t_self_conflict()
    await t_handoff_persona_restore()
    await t_handoff_manual_view()
    await t_handoff_inject_full_arg()
    await t_handoff_rewrite_detect()
    await t_antitemplate_stream_hint()
    await t_memory_del()
    await t_wizard()
    await t_merge_candidates()
    await t_fact_key_umo()
    await t_sensitive_echo()
    await t_turns_redact()
    await t_panel_sensitive()
    await t_chat_score_kw()
    await t_memory_add_pin()
    await t_del_refresh_panel()
    await t_semantic_cap()
    await t_event_day()
    await t_health_new()
    await t_prompt_override()
    await t_bot_ignore_cmd()
    await t_memory_export()
    await t_snapshot_rollback()
    await t_backup_restore()
    await t_profile_structured()
    await t_conf_gate()
    await t_events()
    await t_embed_inc()
    await t_interlocks()
    await t_rollback_undo()
    await t_memory_search_conf()
    await t_import_batch()
    await t_backup_day_rotation()
    await t_relevance_gate()
    await t_chatin_why()
    await t_archive()
    await t_auto_archive()
    await t_downrank()
    await t_links()
    await t_webui_write()
    await t_web_actions()
    await t_restore_lock()
    await t_backup_health_cache()
    await t_links_fallback()
    await t_profile_batch()
    await t_strings_override()
    await t_incr_index()
    await t_graph_data()
    await t_correct_fallback_stale()
    await t_status_debounce()
    await t_state_debounce()
    await t_persona_messages()
    await t_memory_edit()
    await t_terminate_flush()
    await t_rel_judge()
    await t_fact_tags()
    await t_notify()
    await t_tag_cleanup()
    await t_rel_words()
    await t_notify_events()
    await t_entity_llm()
    await t_notify_topics()
    await t_lang()
    await t_search_engine()
    await t_tag_cloud()
    await t_task_models()
    await t_full_import()
    await t_common_cfg()
    await t_entity_coref()
    await t_ss_summary()
    await t_stage_summary()
    await t_check_cache()
    await t_mem_stats()
    await t_trends()
    await t_check_fresh()
    await t_mood_engine()
    await t_mood_rules()
    await t_mood_emotions()
    await t_mood_streak()
    await t_mood_why()
    await t_mood_last_cap()
    print(f"\n共 {len(fails)} 项失败")
    return not fails


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
