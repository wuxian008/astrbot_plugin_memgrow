#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""残留检查：更新/改名/删功能后，确认没有把旧东西留在代码、配置和文档里。

检查项：
1. 已删功能词不在「代码 + 配置 schema + 面板」里出现（文档/历史日志允许）；
2. 旧插件 id（astrbot_plugin_cache_first）不在代码与 metadata 里出现；
3. 版本号三处一致：core.py VERSION / metadata.yaml version / README 标题；
4. 指令数与配置数与 README、功能说明 的声明一致。

用法：python3 tools/check_residue.py   （非 0 退出 = 有残留）
"""
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ---- 1) 已删功能词：只扫代码/配置/面板（文档是叙述，允许出现历史） ----
DELETED_WORDS = {
    "联网搜索": r"联网搜索", "web_search": r"web_search",
    "识图": r"识图", "群流": r"群流",
    "时间冻结": r"时间冻结", "cf_time": r"cf_time",
    "戳一戳": r"戳一戳", "主动消息": r"主动消息",
    "proactive": r"proactive", "群聊上下文": r"群聊上下文",
    "空注释·搜索": r"(?m)^\s*#\s*搜索\s*$",
}

# 允许出现的例外（回归测试断言“旧功能不存在”，是有意保留的）
ALLOW_LINES = [r'check\("时间冻结已删除']
scan_files = sorted(ROOT.glob("*.py")) + sorted(ROOT.glob("tests/*.py")) \
    + [ROOT / "views" / "panel" / "index.html",
       ROOT / "views" / "panel" / "app.js"]
hits = []
for f in scan_files:
    if f.name in ("check_residue.py",):
        continue
    text = f.read_text(encoding="utf-8", errors="replace")
    lines = text.split("\n")
    for label, pat in DELETED_WORDS.items():
        for m in re.finditer(pat, text):
            line = text[: m.start()].count("\n") + 1
            src_line = lines[line - 1] if 0 <= line - 1 < len(lines) else ""
            if any(re.search(a, src_line) for a in ALLOW_LINES):
                continue
            hits.append(f"{f.name}:{line}「{label}」")
check("已删功能词无残留（代码/测试/面板）", not hits, hits[:8])

# ---- 2) 旧 id 残留 ----
old_id_hits = []
for f in sorted(ROOT.glob("*.py")) + sorted(ROOT.glob("tests/*.py")):
    text = f.read_text(encoding="utf-8", errors="replace")
    for m in re.finditer(r"astrbot_plugin_cache_first", text):
        line = text[: m.start()].count("\n") + 1
        old_id_hits.append(f"{f.name}:{line}")
meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
if "astrbot_plugin_cache_first" in meta:
    old_id_hits.append("metadata.yaml")
check("旧 id 无残留（代码/测试/metadata）", not old_id_hits, old_id_hits[:8])

# ---- 3) 版本号一致 ----
core = (ROOT / "core.py").read_text(encoding="utf-8")
base = (ROOT / "memgrow_core" / "base.py").read_text(encoding="utf-8")
m = re.search(r'VERSION\s*=\s*"([^"]+)"', core) or \
    re.search(r'VERSION\s*=\s*"([^"]+)"', base)
core_ver = m.group(1) if m else "?"
m = re.search(r"^version:\s*(\S+)", meta, re.M)
meta_ver = m.group(1) if m else "?"
readme = (ROOT / "README.md").read_text(encoding="utf-8")
m = re.search(r"v(\d+\.\d+\.\d+)", readme.split("\n", 1)[0])
readme_ver = m.group(1) if m else "?"
check("版本号一致（core/metadata/README）",
      core_ver == meta_ver == readme_ver, (core_ver, meta_ver, readme_ver))

# ---- 4) 指令数/配置数 与文档声明一致 ----
main_py = (ROOT / "main.py").read_text(encoding="utf-8")
n_cmd = len(re.findall(r'@filter\.command\(\s*"', main_py))
schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
n_cfg = len(schema)

def find_counts(text):
    a = re.search(r"指令[：:]\s*(\d+)\s*条", text)
    b = re.search(r"配置[：:]\s*(\d+)\s*项", text)
    return (int(a.group(1)) if a else None, int(b.group(1)) if b else None)

r_cmd, r_cfg = find_counts(readme)
check("README 指令数一致", r_cmd == n_cmd, (r_cmd, n_cmd))
check("README 配置数一致", r_cfg == n_cfg, (r_cfg, n_cfg))

doc = (ROOT / "docs" / "功能说明与影响.md")
if doc.exists():
    d_cmd, d_cfg = find_counts(doc.read_text(encoding="utf-8"))
    check("功能说明 指令数一致", d_cmd in (None, n_cmd), (d_cmd, n_cmd))
    check("功能说明 配置数一致", d_cfg in (None, n_cfg), (d_cfg, n_cfg))

print(f"\n共 {len(fails)} 项失败")
sys.exit(1 if fails else 0)
