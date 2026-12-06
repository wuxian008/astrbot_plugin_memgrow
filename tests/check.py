# -*- coding: utf-8 -*-
"""静态自检：编译、配置覆盖、指令唯一、危险调用。

用法：python3 tests/check.py
退出码 0 表示通过。
"""
import json
import pathlib
import py_compile
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
MAIN = ROOT / "main.py"
SCHEMA = ROOT / "_conf_schema.json"
fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


try:
    py_compile.compile(str(MAIN), doraise=True)
    check("main.py 可编译", True)
except Exception as e:  # noqa: BLE001
    check("main.py 可编译", False, e)

_compile_bad = []
for _sub in ("paths.py", "core.py", "store.py", "memory.py",
             "persona.py", "diary.py", "chat.py", "ops.py", "state.py",
             "llm.py", "gate.py", "admin.py", "mood.py", "selfmem.py"):
    pass
for _p in list(ROOT.glob("*.py")) + list((ROOT / "memgrow_core").glob("*.py")):
    _sub = str(_p.relative_to(ROOT))
    try:
        py_compile.compile(str(ROOT / _sub), doraise=True)
    except Exception as e:  # noqa: BLE001
        _compile_bad.append(f"{_sub}: {e}")
check("全部模块可编译", not _compile_bad, _compile_bad[:3])

src = MAIN.read_text(encoding="utf-8")
# 拆分后，配置项引用分散在 main.py + 各子模块里，全部扫一遍
modules_src = src
for sub in [str(x.relative_to(ROOT)) for x in
            list(ROOT.glob("*.py")) + list((ROOT / "memgrow_core").glob("*.py"))]:
    p = ROOT / sub
    if p.exists():
        modules_src += "\n" + p.read_text(encoding="utf-8")

cfg = json.loads(SCHEMA.read_text(encoding="utf-8"))
used = set(re.findall(r'cfg\.get\(\s*"([^"]+)"', modules_src)) | set(
    re.findall(r'_cfg_f\(\s*"([^"]+)"', modules_src))
check("配置项全部有定义", not (used - set(cfg)), sorted(used - set(cfg)))
check("配置项全部被使用", not (set(cfg) - used), sorted(set(cfg) - used))

# 配置类型必须是 AstrBot 支持的（'str' 会直接导致插件加载失败）
allowed_types = {"int", "float", "bool", "string", "text"}
bad_types = {k: v.get("type") for k, v in cfg.items()
             if v.get("type") not in allowed_types}
check("配置类型均为受支持类型", not bad_types, bad_types)

# /cf_set 白名单（_SET_SPEC）的键必须在 schema 里有定义（两处登记防漏）
m_spec = re.search(r"_SET_SPEC = \{(.*?)\n    \}", src, re.S)
spec_keys = set(re.findall(r'"([a-z_0-9]+)"\s*:\s*\("', m_spec.group(1))) if m_spec else set()
check("_SET_SPEC 键均在 schema 中", not (spec_keys - set(cfg)),
      sorted(spec_keys - set(cfg)))

# 官方 i18n 语言包（.astrbot-plugin/i18n/en-US.json）存在且结构合法
i18n_p = ROOT / ".astrbot-plugin" / "i18n" / "en-US.json"
try:
    i18n_data = json.loads(i18n_p.read_text(encoding="utf-8"))
    check("官方 i18n 语言包有效",
          isinstance(i18n_data, dict) and "metadata" in i18n_data
          and "config" in i18n_data,
          list(i18n_data.keys())[:3] if isinstance(i18n_data, dict) else type(i18n_data))
except Exception as e:
    check("官方 i18n 语言包有效", False, e)

# 面板 JS 已拆分到 app.js 且被 index.html 引用
try:
    panel_html = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    app_js = ROOT / "views" / "panel" / "app.js"
    check("面板 JS 拆分且被引用",
          app_js.exists() and "app.js" in panel_html
          and "startEdit" in app_js.read_text(encoding="utf-8"),
          (app_js.exists(), "app.js" in panel_html))
except Exception as e:
    check("面板 JS 拆分且被引用", False, e)

# 情绪规则键与判读词表对齐（默认规则键必须在默认判读词表内，防永远不命中）
try:
    mood_src = (ROOT / "mood.py").read_text(encoding="utf-8")
    default_emotions = {x.strip() for x in str(
        cfg.get("mood_emotions", {}).get("default", "")).replace("，", ",").split(",")
        if x.strip()}
    rule_keys = set(re.findall(r'"([^"]+)": \{"care"', mood_src))
    check("默认情绪规则键均在判读词表内", rule_keys <= default_emotions,
          rule_keys - default_emotions)
except Exception as e:
    check("默认情绪规则键均在判读词表内", False, e)

# 指令/钩子装饰器必须在 main.py（AstrBot 按模块路径绑定 handler）
cmds = re.findall(r'@filter\.command\(\s*"([^"]+)"', src)
dups = {c for c in cmds if cmds.count(c) > 1}
check("指令无重复", not dups, dups)

# 与 AstrBot 内置指令同名的注册会被后台标记冲突（实测 builtin_commands 的 help）
reserved = {"help"}
bad_reserved = set(cmds) & reserved
check("指令不与内置指令同名", not bad_reserved, sorted(bad_reserved))

from collections import Counter
hooks = Counter(re.findall(
    r"@filter\.(on_llm_request|on_llm_response|event_message_type)", src))
check("钩子注册合理（群/私聊各一个）",
      hooks.get("on_llm_request") == 1 and hooks.get("on_llm_response") == 1
      and hooks.get("event_message_type") == 2, dict(hooks))

# 面板错误响应必须是 error_response(msg, status_code=...)（4.24+ 的签名为关键字参数）
bad_err = re.findall(r"error_response\(\s*\d{3}\s*,", modules_src)
check("面板错误响应参数顺序", not bad_err, bad_err[:3])

# 本地嵌入引擎的锁必须可重入（load_model 持锁时会调用 _probe）
le_src = (ROOT / "memgrow_core" / "localemb.py").read_text(encoding="utf-8")
check("本地嵌入锁可重入", "threading.RLock()" in le_src)

for pat in ("print(", "subprocess.", "os.system(", "eval(", "exec("):
    check(f"无危险调用 {pat}", pat not in modules_src)

# 市场规范：runtime logger 只能来自 astrbot.api，core 不得使用内置 logging
base_src = (ROOT / "memgrow_core" / "base.py").read_text(encoding="utf-8")
check("core 不使用 Python logging",
      "import logging" not in base_src and "logging.getLogger" not in base_src)


print(f"\n共 {len(cmds)} 条指令、{len(cfg)} 个配置项；失败 {len(fails)} 项。")
sys.exit(1 if fails else 0)
