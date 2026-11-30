# -*- coding: utf-8 -*-
"""迁移脚本测试：dry-run / 报告 / 不删源 / 幂等。"""

import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "tools" / "migrate_lite.py"
fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


def run(args):
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          capture_output=True, text=True, timeout=60)


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cf_mig_"))
    plugins = tmp / "data" / "plugins"
    data = tmp / "data" / "plugin_data" / "astrbot_plugin_memgrow"

    diary = plugins / "astrbot_plugin_diary_lite" / "diaries"
    diary.mkdir(parents=True)
    (diary / "2026-01-01.md").write_text("第一篇日记", encoding="utf-8")
    (diary / "2026-01-02-群123.md").write_text("群聊日记", encoding="utf-8")

    evo = plugins / "astrbot_plugin_evo_lite"
    evo.mkdir(parents=True)
    (evo / "facts.json").write_text(json.dumps({
        "facts": [{"text": "用户在做星桥项目"}, {"text": "用户在做星桥项目"},
                  {"text": "短"}, {"text": "长" * 100}]
    }, ensure_ascii=False), encoding="utf-8")

    persona = plugins / "astrbot_plugin_persona_stabilizer"
    persona.mkdir(parents=True)
    (persona / "state.json").write_text(json.dumps(
        {"patch": "关系：朋友；风格：简短"}, ensure_ascii=False), encoding="utf-8")

    # 默认数据目录推断：<root>/data/plugins -> <root>/data/plugin_data/<id>
    guess_root = tmp / "guess" / "data" / "plugins"
    guess_root.mkdir(parents=True)
    rg = subprocess.run([sys.executable, str(SCRIPT), "--plugins-dir", str(guess_root)],
                        capture_output=True, text=True, timeout=60)
    check("默认数据目录推断正确",
          str(tmp / "guess" / "data" / "plugin_data" / "astrbot_plugin_memgrow") in rg.stdout,
          rg.stdout)

    # dry-run：不写任何文件
    r = run(["--plugins-dir", str(plugins), "--data-dir", str(data)])
    check("dry-run 正常退出", r.returncode == 0, r.stderr)
    check("dry-run 不创建数据目录", not data.exists(), list(data.rglob("*")) if data.exists() else "")
    check("dry-run 报告找到日记", "找到 2 个" in r.stdout, r.stdout)
    check("dry-run 标出群聊日记不可迁", "群聊日记" in r.stdout, r.stdout)
    check("dry-run 报告事实与人格", "去重后 1 条可导入" in r.stdout and "找到 patch" in r.stdout, r.stdout)

    # apply
    r = run(["--plugins-dir", str(plugins), "--data-dir", str(data), "--apply"])
    check("apply 正常退出", r.returncode == 0, r.stderr)
    check("只复制日期日记", (data / "diaries" / "2026-01-01.md").exists()
          and not (data / "diaries" / "2026-01-02-群123.md").exists())
    facts_txt = data / "migrate" / "facts_import.txt"
    check("事实清单去重且过滤", facts_txt.exists()
          and facts_txt.read_text(encoding="utf-8").strip() == "用户在做星桥项目",
          facts_txt.read_text(encoding="utf-8") if facts_txt.exists() else "")
    check("人格文本生成", (data / "migrate" / "persona_patch.txt").read_text(encoding="utf-8") == "关系：朋友；风格：简短")
    rep = json.loads((data / "migrate" / "report.json").read_text(encoding="utf-8"))
    check("报告含汇总", rep["diary"]["imported"] == 1 and rep["facts"]["found"] == 4, rep.get("diary"))
    check("源数据未被删除", (diary / "2026-01-01.md").exists()
          and (diary / "2026-01-02-群123.md").exists())

    # 幂等：再跑一次，日记已存在不覆盖
    r = run(["--plugins-dir", str(plugins), "--data-dir", str(data), "--apply"])
    rep2 = json.loads((data / "migrate" / "report.json").read_text(encoding="utf-8"))
    check("重复执行幂等", rep2["diary"]["imported"] == 0 and rep2["diary"]["existing"] == 1, rep2["diary"])

    print(f"\n共 {len(fails)} 项失败")
    return not fails


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
