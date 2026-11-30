# -*- coding: utf-8 -*-
"""千级合成库性能基准（信息型，只有数量级异常才失败，防 O(n²) 回归）。

用法：python3 tests/bench_scale.py
"""
import asyncio
import importlib.util
import os
import pathlib
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location(
    "cf_bench_it", str(ROOT / "tests" / "test_integration.py"))
t = importlib.util.module_from_spec(spec)
spec.loader.exec_module(t)
cf = t.cf

N = 1000
fails = []


def main():
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "bench.db"))
    for i in range(N):
        st.add_fact(f"用户喜欢编号{i}的{'猫狗咖啡爬山电影'[i % 6]}",
                    "fact", "group", "evo", "10001", umo="qq:GroupMessage:1")
    p = t.make_plugin(memory_conflict_scan_enable=True, memory_dedup_enable=True,
                      memory_recall_always=True)
    p.store = st
    p.facts = st.facts()
    p._rebuild_index()

    t0 = time.time()
    p._scan_conflicts()
    p._merge_near_dups()
    dt_scan = time.time() - t0
    print(f"[bench] 扫描+去重 {N} 条: {dt_scan:.2f}s")
    if dt_scan > 120:
        print("FAIL 扫描+去重超过 120s（疑似 O(n²) 回归）")
        fails.append("scan")

    t0 = time.time()
    blk = asyncio.run(p.memory_recall("编号42的咖啡", "group", "10001",
                                      "qq:GroupMessage:1"))
    dt_recall = time.time() - t0
    print(f"[bench] 词面召回 {N} 条: {dt_recall:.2f}s（召回 {len(blk or '')} 字）")
    if dt_recall > 30:
        print("FAIL 词面召回超过 30s（低负载下约 0.05s，防 O(n²) 数量级退化）")
        fails.append("recall")

    t0 = time.time()
    items = [{"text": f"批量新增事实{j}", "kind": "fact", "scope": "group",
              "uid": "10001"} for j in range(100)]
    p._merge_facts(items, umo="qq:GroupMessage:1")
    dt_merge = time.time() - t0
    print(f"[bench] 合并写入 100 条: {dt_merge:.2f}s")
    if dt_merge > 10:
        print("FAIL 合并写入 100 条超过 10s")
        fails.append("merge")

    st.conn.close()
    print(f"\n[bench] 共 {len(fails)} 项失败")
    return not fails


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
