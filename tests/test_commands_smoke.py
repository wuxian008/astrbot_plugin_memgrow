# -*- coding: utf-8 -*-
"""命令冒烟：逐条调用全部指令处理函数，确认「空参数 / 典型参数」都不抛异常。

这类测试补的是"单测覆盖不到的分支"：每个 handler 的最外层入口、参数解析、
权限门禁、空库/有库状态。运行：python3 tests/test_commands_smoke.py
"""
import asyncio
import importlib.util
import inspect
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


spec = importlib.util.spec_from_file_location(
    "cf_smoke_harness", str(ROOT / "tests" / "test_features.py"))
tf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tf)   # 装入 AstrBot 桩并加载插件（不会跑 main()）

p = tf.make_plugin(owner_ids="10001")
p._add_fact("冒烟用事实：用户喜欢美式咖啡", "private", "10001")
_ev = tf._pev("在吗", gid="")


def _args_for(fn):
    out = []
    sig = inspect.signature(fn)
    for _name, prm in list(sig.parameters.items())[1:]:
        ann = prm.annotation
        if ann in (int, "int"):
            out.append(0)
        elif ann is bool:
            out.append(False)
        else:
            out.append("")
    return out


async def _call(fn, ev, args):
    res = fn(ev, *args)
    if inspect.isasyncgen(res):
        async for _ in res:
            pass
    elif inspect.iscoroutine(res):
        await res


async def main():
    names = [n for n in dir(p) if n.startswith("c_") or n.startswith("_cmd_")]
    bad = []
    for n in sorted(names):
        fn = getattr(p, n)
        if not callable(fn):
            continue
        try:
            await _call(fn, _ev, _args_for(fn))
        except Exception as e:  # noqa: BLE001
            bad.append(f"{n}: {type(e).__name__}: {e}")
    check("全部指令空参数不抛异常", not bad, bad[:5])

    # 典型参数（会真正走业务分支）
    cases = [
        ("c_memory", ["search 咖啡"]),
        ("c_memory", ["add 冒烟新增一条事实"]),
        ("c_memory", ["7"]),
        ("c_cf_set", ["chatin_enable off"]),
        ("c_cf_set", ["backup_password 冒烟密码"]),
        ("c_remind", ["20:30 冒烟提醒"]),
        ("c_profile", ["note 10001 冒烟画像"]),
        ("c_profile", ["rel 朋友"]),
        ("c_cf_repair", ["dry-run"]),
        ("c_cf_restore", ["dry-run"]),
        ("c_memory_review", ["ok 999"]),
        ("c_cf_bot_ignore", ["list"]),
        ("c_recall_test", ["昨天喝了什么"]),
        ("c_chatin_why", ["有人在吗"]),
        ("c_mood_why", ["今天好累"]),
        ("c_persona_field", ["style 温柔一点"]),
        ("c_memory_edit", ["1 冒烟编辑后的文本内容"]),
        ("c_cf_import", ["list"]),
    ]
    bad2 = []
    for name, args in cases:
        fn = getattr(p, name, None)
        if fn is None:
            bad2.append(f"{name}: 缺失")
            continue
        try:
            await _call(fn, _ev, args)
        except Exception as e:  # noqa: BLE001
            bad2.append(f"{name}{args}: {type(e).__name__}: {e}")
    check("典型参数不抛异常", not bad2, bad2[:5])

    await p.terminate()
    print(f"\n共 {len(fails)} 项失败")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    asyncio.run(main())
