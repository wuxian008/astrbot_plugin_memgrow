#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 4 个 lite 插件迁移数据到记忆养成（离线脚本）。

特点：
- 默认 dry-run：只打印计划，不写任何文件；
- --apply 才动手，并且**绝不删除/修改 lite 源数据**；
- 生成 report.json，逐项说明迁了什么、跳了什么、为什么；
- 幂等：日记同名不覆盖；事实清单可反复生成，导入命令自己会去重。

用法（在 AstrBot 根目录）：
    python3 data/plugins/astrbot_plugin_memgrow/tools/migrate_lite.py
    python3 .../migrate_lite.py --apply

可选：
    --data-dir   bundle 数据目录（默认自动推断 data/plugin_data/astrbot_plugin_memgrow）
    --plugins-dir lite 插件所在目录（默认 data/plugins）
    --json       把报告打到 stdout
"""

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path

LITE_DIRS = {
    "diary": "astrbot_plugin_diary_lite",
    "evo": "astrbot_plugin_evo_lite",
    "persona": "astrbot_plugin_persona_stabilizer",
    "chat_in": "astrbot_plugin_chat_in_lite",
}
DATE_MD = re.compile(r"^\d{4}-\d{2}-\d{2}\.md$")


def guess_data_dir(plugins_dir: Path) -> Path:
    # 插件目录通常是 <root>/data/plugins，数据在 <root>/data/plugin_data/<id>
    try:
        return plugins_dir.resolve().parent / "plugin_data" / "astrbot_plugin_memgrow"
    except Exception:
        return Path.cwd() / "data" / "plugin_data" / "astrbot_plugin_memgrow"


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def plan(plugins_dir: Path, data_dir: Path):
    rep = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": "dry-run",
        "plugins_dir": str(plugins_dir),
        "data_dir": str(data_dir),
        "diary": {"found": 0, "dates": [], "unsupported": []},
        "facts": {"found": 0, "unique": [], "skipped": []},
        "persona": {"found": False, "chars": 0, "patch": ""},
        "chat_in": {"note": "只有运行状态，无需迁移"},
        "warnings": [],
    }

    diary_dir = plugins_dir / LITE_DIRS["diary"] / "diaries"
    if diary_dir.is_dir():
        for f in sorted(diary_dir.glob("*.md")):
            rep["diary"]["found"] += 1
            if DATE_MD.match(f.name):
                rep["diary"]["dates"].append(f.name)
            else:
                rep["diary"]["unsupported"].append(f.name)
    else:
        rep["warnings"].append(f"未找到 {diary_dir}")

    seen = set()
    facts_file = plugins_dir / LITE_DIRS["evo"] / "facts.json"
    if facts_file.is_file():
        data = read_json(facts_file) or {}
        items = data.get("facts") if isinstance(data, dict) else data
        for it in items or []:
            text = str((it or {}).get("text") if isinstance(it, dict) else it or "").strip()
            if not text:
                continue
            rep["facts"]["found"] += 1
            if not (2 <= len(text) <= 80):
                rep["facts"]["skipped"].append({"text": text[:40], "reason": "长度不在 2-80"})
                continue
            if text not in seen:
                seen.add(text)
                rep["facts"]["unique"].append(text)
    else:
        rep["warnings"].append(f"未找到 {facts_file}")

    persona_file = plugins_dir / LITE_DIRS["persona"] / "state.json"
    if persona_file.is_file():
        st = read_json(persona_file) or {}
        patch = str(st.get("patch") or "").strip()
        if patch:
            rep["persona"].update(found=True, chars=len(patch), patch=patch[:400])

    return rep


def apply(rep, data_dir: Path):
    rep["mode"] = "apply"
    data_dir.mkdir(parents=True, exist_ok=True)
    diary_out = data_dir / "diaries"
    migrate_dir = data_dir / "migrate"
    migrate_dir.mkdir(parents=True, exist_ok=True)

    # 日记：只迁“日期.md”，同名不覆盖；群聊日记不动，报告里列出
    imported = existing = 0
    if rep["diary"]["dates"]:
        diary_out.mkdir(exist_ok=True)
        src_dir = Path(rep["plugins_dir"]) / LITE_DIRS["diary"] / "diaries"
        for name in rep["diary"]["dates"]:
            dst = diary_out / name
            if dst.exists():
                existing += 1
                continue
            shutil.copy2(src_dir / name, dst)
            imported += 1
    rep["diary"].update(imported=imported, existing=existing)

    # 事实：生成清单，交给 /memory_import（不直接写 DB，避免 schema 耦合）
    facts_path = migrate_dir / "facts_import.txt"
    facts_path.write_text("\n".join(rep["facts"]["unique"]), encoding="utf-8")
    rep["facts"]["output"] = str(facts_path)

    # 人格：生成文本，交给 /persona_apply；不覆盖现有 patch
    persona_path = migrate_dir / "persona_patch.txt"
    persona_path.write_text(rep["persona"]["patch"], encoding="utf-8")
    rep["persona"]["output"] = str(persona_path)

    report_path = migrate_dir / "report.json"
    rep["report_path"] = str(report_path)
    report_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    return rep


def print_summary(rep):
    d, f, p = rep["diary"], rep["facts"], rep["persona"]
    print(f"[{rep['mode']}] 数据目录：{rep['data_dir']}")
    print(f"日记：找到 {d['found']} 个，可迁 {len(d['dates'])}，"
          f"已存在 {d.get('existing', 0)}，本次复制 {d.get('imported', 0)}")
    if d["unsupported"]:
        print(f"  跳过（群聊日记，/diary 不识别）：{', '.join(d['unsupported'][:6])}"
              + (" …" if len(d["unsupported"]) > 6 else ""))
    print(f"事实：找到 {f['found']} 条，去重后 {len(f['unique'])} 条可导入，"
          f"格式不符 {len(f['skipped'])} 条")
    if f.get("output"):
        print(f"  清单：{f['output']}（把内容贴到私聊，前一行加 /memory_import）")
    print(f"人格：{'找到 patch，' + str(p['chars']) + ' 字' if p['found'] else '未找到 patch'}")
    if p.get("output") and p["found"]:
        print(f"  文本：{p['output']}（用 /persona_apply 应用；不会覆盖现有补丁）")
    print("主动/接话：只迁运行状态没有意义，已跳过")
    for w in rep["warnings"]:
        print("注意：" + w)
    if rep["mode"] == "dry-run":
        print("\n这是预演，没有写任何文件。确认后加 --apply 执行；源数据不会被删除。")
    else:
        print(f"\n完成。报告：{rep.get('report_path')}")
        print("源数据保持原样；确认日记/记忆/人格都正常后，再手动停用并删除 lite 插件。")


def main(argv=None):
    ap = argparse.ArgumentParser(description="从 lite 插件迁移到记忆养成")
    ap.add_argument("--data-dir", default="", help="bundle 数据目录")
    ap.add_argument("--plugins-dir", default="data/plugins", help="lite 插件所在目录")
    ap.add_argument("--apply", action="store_true", help="真正写入（默认 dry-run）")
    ap.add_argument("--json", action="store_true", help="把报告打到 stdout")
    args = ap.parse_args(argv)

    plugins_dir = Path(args.plugins_dir)
    data_dir = Path(args.data_dir) if args.data_dir else guess_data_dir(plugins_dir)
    rep = plan(plugins_dir, data_dir)
    if args.apply:
        rep = apply(rep, data_dir)
    print_summary(rep)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
