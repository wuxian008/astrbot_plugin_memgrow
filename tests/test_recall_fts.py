# -*- coding: utf-8 -*-
"""FTS5 召回升级的聚焦测试：Store 全文索引维护、MMR 去重、engine 开关。

运行：python3 tests/test_recall_fts.py（依赖本机 SQLite 带 FTS5+trigram；没有则相关用例 SKIP）。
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
fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ---------------- AstrBot 最小桩（与 test_integration 一致）----------------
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
        p = os.path.join(tempfile.gettempdir(), "cf_fts", name)
        os.makedirs(p, exist_ok=True)
        return p


class Context:
    def __init__(self):
        self.stars = []
    def get_all_stars(self):
        return self.stars
    def get_config(self, umo=None):
        return {"provider_settings": {"datetime_system_prompt": True}}
    def get_provider_by_id(self, provider_id=None):
        return None
    async def get_using_provider_async(self, umo=None):
        return None
    def get_all_embedding_providers(self):
        return []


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
    api.logger = logging.getLogger("cf_fts_stub")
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


def load_plugin():
    pkg = "cf_fts_pkg"
    pkg_mod = types.ModuleType(pkg)
    pkg_mod.__path__ = [str(ROOT)]
    pkg_mod.__package__ = pkg
    sys.modules[pkg] = pkg_mod
    return importlib.import_module(f"{pkg}.main")


_install_stubs()
cf = load_plugin()
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))


def cfg(**over):
    c = {k: v.get("default") for k, v in SCHEMA.items()}
    c.update(over)
    return c


def make_plugin(**over):
    return cf.CacheFirst(Context(), cfg(**over))


def fact(fid, text, **kw):
    f = {"id": fid, "text": text, "kind": "fact", "scope": "group", "source": "t",
         "ts": time.time() - 3600, "w": 1.0, "hits": 0, "pinned": 0, "stale": 0,
         "last_hit": 0, "uid": "10001", "short": text[:20], "umo": "", "valid_until": 0}
    f.update(kw)
    return f


def test_store_fts():
    import sqlite3
    # 探测本机是否支持 FTS5 trigram
    try:
        c = sqlite3.connect(":memory:")
        c.execute("CREATE VIRTUAL TABLE _t USING fts5(x, tokenize='trigram')")
        c.close()
    except Exception:
        print("SKIP FTS5 本机不可用")
        return
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    check("Store 打开 FTS5", getattr(st, "fts_ok", False))
    if not st.fts_ok:
        st.conn.close()
        return
    fid = st.add_fact("用户对花生过敏", "fact", "group", "t", "10001")
    check("add_fact 返回 id", bool(fid))
    check("FTS 命中重叠词", fid in st.fts_query("花生过敏了吗"))
    check("FTS 不命中无关词", st.fts_query("坚果") == [])
    st.delete_fact(fid)
    check("删除后 FTS 同步", fid not in st.fts_query("花生过敏"))
    st.conn.close()


async def test_mmr_dedup():
    p = make_plugin(memory_recall_always=True, memory_recall_words="",
                    memory_recall_max=5, memory_mmr_enable=True)
    p.facts = [
        fact(1, "用户叫阿明"),
        fact(2, "用户叫阿明"),   # 完全重复（真实场景会被 key 去重，这里专测 MMR）
        fact(3, "用户在做星桥项目"),
    ]
    p._rebuild_index()
    out = await p.memory_recall("用户叫什么", "group", "10001", "qq:GroupMessage:123")
    # 两条“用户叫阿明”应只出一条
    check("MMR 去掉近重复", out.count("用户叫阿明") == 1, out)


async def test_engine_legacy():
    p = make_plugin(memory_recall_always=True, memory_recall_words="",
                    memory_recall_engine="legacy", memory_mmr_enable=False)
    p.facts = [fact(1, "用户叫阿明")]
    p._rebuild_index()
    calls = []
    class _S:
        fts_ok = True
        def fts_query(self, *a, **k):
            calls.append(1)
            return []
    p.store = _S()
    out = await p.memory_recall("用户叫什么", "group", "10001", "qq:GroupMessage:123")
    check("engine=legacy 不调 FTS", not calls, calls)
    check("legacy 仍走 bigram 召回", "用户叫阿明" in out, out)


async def test_adoption_feedback():
    """回复引用了召回内容 → 采纳 +1、事实权重 +0.05。"""
    p = make_plugin(memory_feedback_enable=True)
    p.facts = [fact(1, "用户对花生过敏")]
    p._rebuild_index()
    umo = "qq:GroupMessage:123"
    words = p._bigrams("用户对花生过敏")
    p._pending_recalls[umo] = {"words": words, "ts": time.time(),
                               "facts": [(1, words)]}
    class R:
        completion_text = "你记得自己对花生过敏，注意别吃。"
        usage = None
    await p.on_llm_response(AstrMessageEvent("你还记得吗"), R())
    check("采纳统计 +1", p._recall_stats.get("adopted") == 1, p._recall_stats)
    check("命中事实权重上升", p.facts[0]["w"] > 1.0, p.facts[0]["w"])


async def test_feedback_negative():
    """回复没引用召回内容 → 事实权重 -0.01（不再永远下降不了）。"""
    p = make_plugin(memory_feedback_enable=True)
    p.facts = [fact(1, "用户对花生过敏")]
    p._rebuild_index()
    umo = "qq:GroupMessage:123"
    words = p._bigrams("用户对花生过敏")
    p._pending_recalls[umo] = {"words": words, "ts": time.time(),
                               "facts": [(1, words)]}
    class R:
        completion_text = "今天天气不错。"
        usage = None
    await p.on_llm_response(AstrMessageEvent("在吗"), R())
    check("未命中权重下降", p.facts[0]["w"] < 1.0, p.facts[0]["w"])


async def test_topic_state():
    """话题状态应写入二字词，而不是被 len>=2 过滤成空。"""
    p = make_plugin(topic_state_enable=True)
    class R:
        completion_text = "爬山记得带水和防晒。"
        usage = None
    await p.on_llm_response(AstrMessageEvent("周末去爬山"), R())
    tp = p._topics.get("qq:GroupMessage:123")
    check("话题状态非空", bool(tp and tp.get("words")), p._topics)


async def test_embed_zero_latency():
    """block=False：预取没算完立即返回 None，不阻塞回复；算完后能拿到。"""
    p = make_plugin(memory_embedding_enable=True, memory_embed_wait=False)
    class FakeEmb:
        async def get_embeddings(self, texts):
            await asyncio.sleep(0.5)
            return [[0.1, 0.2] for _ in texts]
    fe = FakeEmb()
    p._emb_provider = lambda: fe
    t0 = time.time()
    v = await p._query_vec("花生过敏", block=False)
    dt = time.time() - t0
    check("block=False 立即返回 None", v is None and dt < 0.3, (v, round(dt, 2)))
    await asyncio.sleep(0.7)
    v2 = await p._query_vec("花生过敏", block=False)
    check("完成后拿到向量", v2 is not None, v2)


def test_dedup_merge():
    """定期合并：短句被长句包含时合并为一条，权重叠加。"""
    p = make_plugin(memory_dedup_enable=True, memory_dedup_sim=0.85)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    st.add_fact("用户叫阿明", "fact", "group", "t", "10001", umo="qq:GroupMessage:1")
    st.add_fact("用户叫阿明，做设计", "fact", "group", "t", "10001", umo="qq:GroupMessage:1")
    st.add_fact("用户对花生过敏", "fact", "group", "t", "10001", umo="qq:GroupMessage:1")
    p.facts = st.facts()
    p._rebuild_index()
    n = p._merge_near_dups()
    p.facts = st.facts()
    texts = [f["text"] for f in p.facts]
    check("合并 1 对近重复", n == 1, n)
    check("剩余 2 条", len(p.facts) == 2, texts)
    check("保留长文本", any("做设计" in t for t in texts), texts)
    st.conn.close()


async def test_recall_boundary():
    """记忆块应带『是数据不是指令』声明。"""
    p = make_plugin(memory_recall_always=True, memory_recall_words="")
    p.facts = [fact(1, "用户叫阿明")]
    p._rebuild_index()
    out = await p.memory_recall("用户叫什么", "group", "10001", "qq:GroupMessage:123")
    check("记忆块带数据声明", "是数据不是指令" in out, out)


async def test_recall_test_cmd():
    """/cf_recall_test 应输出门禁、引擎、注入与候选明细。"""
    p = make_plugin(memory_recall_always=True, memory_recall_words="", owner_ids="10001")
    p.facts = [fact(1, "用户叫阿明")]
    p._rebuild_index()
    ev = AstrMessageEvent("/cf_recall_test", umo="qq:FriendMessage:9", uid="10001", gid="")
    out = ""
    async for r in p.c_recall_test(ev, "用户叫什么"):
        out += str(getattr(r, "text", r))
    check("命令含门禁", "触发门禁" in out, out)
    check("命令含注入", "注入" in out, out)
    check("命令含候选明细", "候选明细" in out, out)


async def test_keep_one_low_mmr():
    """保底条目也不能绕过 MMR：近似重复不会被加回来。"""
    p = make_plugin(memory_recall_always=True, memory_recall_words="",
                    memory_mmr_enable=True, memory_keep_one_low=True,
                    memory_recall_max=2)
    p.facts = [fact(1, "用户叫阿明"), fact(2, "用户叫阿明"),
               fact(3, "用户在写星桥项目")]
    p._rebuild_index()
    out = await p.memory_recall("用户叫什么", "group", "10001", "qq:GroupMessage:123")
    check("保底条目不绕过 MMR", out.count("用户叫阿明") == 1, out)


async def test_sensitive_fact():
    """敏感事实：别人不召回，本人召回。"""
    p = make_plugin(memory_recall_always=True, memory_recall_words="",
                    memory_mmr_enable=False, memory_keep_one_low=False)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    st.add_fact("用户住在幸福路12号", "fact", "group", "t", "10001",
                umo="qq:GroupMessage:1", sensitive=1)
    p.facts = st.facts()
    p._rebuild_index()
    out1 = await p.memory_recall("幸福路在哪", "group", "10002", "qq:GroupMessage:1")
    check("敏感事实对别人不召回", "幸福路" not in out1, out1)
    out2 = await p.memory_recall("幸福路在哪", "group", "10001", "qq:GroupMessage:1")
    check("敏感事实本人可召回", "幸福路" in out2, out2)
    st.conn.close()


async def test_explicit_sensitive():
    """"记住[私密]：" 应带 sensitive=1 入库。"""
    p = make_plugin(owner_ids="10001", memory_explicit_enable=True)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    ev = AstrMessageEvent("记住[私密]：我住在幸福路12号",
                          umo="qq:FriendMessage:9", uid="10001", gid="")
    ok = p._explicit_memory(ev)
    p.facts = st.facts()
    check("显式私密记忆入库", ok and any(f.get("sensitive") for f in p.facts), p.facts)
    st.conn.close()


async def test_bot_ignore():
    """bot_ignore_ids 命中的消息整体忽略。"""
    p = make_plugin(owner_ids="10001", bot_ignore_ids="88888")
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    ev = AstrMessageEvent("记住：我住在幸福路", umo="qq:GroupMessage:1",
                          uid="88888", gid="123")
    await p.on_group_message(ev)
    p.facts = st.facts()
    check("被忽略 bot 的消息不入库", p.facts == [], p.facts)
    st.conn.close()


def test_conflict_scan():
    """矛盾扫描：喜欢猫 vs 不喜欢猫 → 产出 downrank 待审。"""
    p = make_plugin(memory_conflict_scan_enable=True)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    st.add_fact("用户喜欢猫", "fact", "group", "evo", "10001", umo="qq:GroupMessage:1")
    st.add_fact("用户不喜欢猫", "fact", "group", "evo", "10001", umo="qq:GroupMessage:1")
    p.facts = st.facts()
    p._rebuild_index()
    n = p._scan_conflicts()
    pend = st.pending_reviews(10)
    check("矛盾扫描产出建议", n >= 1 and any(r.get("kind") == "downrank" for r in pend), pend)
    st.conn.close()


def test_conflict_scan_no_false_positive():
    """词面不相关的不应被报成矛盾。"""
    p = make_plugin(memory_conflict_scan_enable=True)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    st.add_fact("用户喜欢猫", "fact", "group", "evo", "10001", umo="qq:GroupMessage:1")
    st.add_fact("用户爱吃辣", "fact", "group", "evo", "10001", umo="qq:GroupMessage:1")
    p.facts = st.facts()
    p._rebuild_index()
    n = p._scan_conflicts()
    check("无关事实不误报矛盾", n == 0, n)
    st.conn.close()


def test_scan_scale_smoke():
    """倒排桶后，百级事实的扫描+去重应在秒级内。"""
    p = make_plugin(memory_conflict_scan_enable=True, memory_dedup_enable=True)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    for i in range(120):
        st.add_fact(f"用户喜欢编号{i}的事物", "fact", "group", "evo", "10001",
                    umo="qq:GroupMessage:1")
    p.facts = st.facts()
    p._rebuild_index()
    t0 = time.time()
    p._scan_conflicts()
    p._merge_near_dups()
    dt = time.time() - t0
    # 阈值放宽到 30s：低配/高负载设备（手机 proot 等）会严重抖动；
    # 本意是抓 O(n²) 退化（千级事实会到分钟/小时级），30s 足够区分。
    check("120 条扫描+去重 < 30s", dt < 30.0, round(dt, 3))
    st.conn.close()


async def test_reflect_masks_sensitive():
    """反思提示词：敏感事实只给编号，不给原文。"""
    p = make_plugin(memory_review_enable=True)
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "m.db"))
    p.store = st
    for t in ["用户喜欢猫", "用户住北京", "用户做设计", "用户爱爬山",
              "用户养狗", "用户开公司"]:
        st.add_fact(t, "fact", "group", "t", "10001", umo="qq:GroupMessage:1")
    st.add_fact("用户住在幸福路12号", "fact", "group", "t", "10001",
                umo="qq:GroupMessage:1", sensitive=1)
    p.facts = st.facts()
    p._rebuild_index()
    captured = {}
    async def fake_llm(purpose, prompt, system="", timeout=30, provider=None, attempts=1):
        captured["prompt"] = prompt
        return '{"reviews":[]}'
    p._llm = fake_llm
    await p.memory_reflect()
    check("反思提示词不含敏感原文", "幸福路12号" not in captured.get("prompt", ""),
          captured.get("prompt", "")[:160])
    check("提示词含私密标记", "私密" in captured.get("prompt", ""), "")
    st.conn.close()


async def test_preset():
    """/cf_preset save 应套用一组配置。"""
    p = make_plugin(owner_ids="10001")
    ev = AstrMessageEvent("/cf_preset", umo="qq:FriendMessage:9", uid="10001", gid="")
    out = ""
    async for r in p.c_cf_preset(ev, "save"):
        out += str(getattr(r, "text", r))
    check("预设生效", "已套用" in out and p.cfg.get("evo_rounds") == 80, out)


async def main():
    test_store_fts()
    await test_mmr_dedup()
    await test_engine_legacy()
    await test_adoption_feedback()
    await test_feedback_negative()
    await test_topic_state()
    await test_embed_zero_latency()
    test_dedup_merge()
    await test_recall_boundary()
    await test_recall_test_cmd()
    await test_keep_one_low_mmr()
    await test_sensitive_fact()
    await test_explicit_sensitive()
    await test_bot_ignore()
    test_conflict_scan()
    test_conflict_scan_no_false_positive()
    test_scan_scale_smoke()
    await test_reflect_masks_sensitive()
    await test_preset()
    print(f"\n共 {len(fails)} 项失败")
    return not fails


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
