# -*- coding: utf-8 -*-
"""核心包独立性冒烟：不装 AstrBot、不加载插件 main，直接用 memgrow_core。"""
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# 1) 核心文件不能出现 AstrBot import
core_files = sorted((ROOT / "memgrow_core").glob("*.py"))
bad = []
for p in core_files:
    text = p.read_text(encoding="utf-8")
    if "import astrbot" in text or "from astrbot" in text:
        bad.append(p.name)
check("核心包无 AstrBot import", not bad, bad)

# 2) 核心可独立导入
try:
    from memgrow_core.store import Store
    from memgrow_core.base import VERSION
    from memgrow_core.contracts import TurnInput
    import memgrow_core.memory, memgrow_core.persona, memgrow_core.diary
    import memgrow_core.selfmem, memgrow_core.mood, memgrow_core.state
    import memgrow_core.llm, memgrow_core.ops, memgrow_core.localemb
    import memgrow_core.backup_crypto, memgrow_core.alloc  # noqa: F401
    check("核心可独立导入", True)
except Exception as e:  # noqa: BLE001
    check("核心可独立导入", False, repr(e))
    print(f"\n共 {len(fails)} 项失败")
    sys.exit(1)

# 3) Store 冒烟：写入/读取/删除
tmp = tempfile.mkdtemp(prefix="memgrow_core_")
st = Store(str(pathlib.Path(tmp) / "memory.db"))
try:
    st.add_fact("用户喜欢核心测试咖啡", "fact", "private", "test", "10001",
                speaker="user", quote="我喜欢核心测试咖啡", verified=1)
    rows = st.facts()
    row = next((r for r in rows if "核心测试咖啡" in str(r.get("text"))), {})
    check("核心 Store 可写读", bool(row), rows[:2])
    check("事实保留 speaker/quote/verified",
          row.get("speaker") == "user" and row.get("quote") and row.get("verified") == 1, row)
    # 最后命中很新 -> 不应被归档；从未命中且很旧 -> 应被归档
    old = st.add_fact("用户很久以前提过的旧事", "fact", "private", "test", "10001")
    fresh = st.add_fact("用户最近提过的新事", "fact", "private", "test", "10001")
    st.conn.execute("UPDATE facts SET ts=1, last_hit=0 WHERE id=?", (old,))
    st.conn.execute("UPDATE facts SET ts=1, last_hit=? WHERE id=?",
                    (time.time(), fresh))
    st.conn.commit()
    st.auto_archive(time.time() - 86400)
    got = {r["id"]: r for r in st.facts()}
    check("归档按最后命中", got[old]["archived"] == 1 and got[fresh]["archived"] == 0,
          (got[old].get("archived"), got[fresh].get("archived")))
    check("核心版本号", bool(VERSION), VERSION)
    check("核心契约可用", TurnInput("t1", "s1", "u1").turn_id == "t1")
finally:
    try:
        st.conn.close()
    except Exception:
        pass

print(f"\n共 {len(fails)} 项失败")
sys.exit(1 if fails else 0)
