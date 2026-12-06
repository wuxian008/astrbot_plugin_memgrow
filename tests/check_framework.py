# -*- coding: utf-8 -*-
"""框架兼容性静态检查：确认插件依赖的 AstrBot 接口还在。

不是运行时测试，而是直接读 AstrBot 源码做断言；找不到源码就跳过（退出 0）。
用法：ASTRBOT_SRC=/path/to/astrbot/src/astrbot python3 tests/check_framework.py
"""

import os
import pathlib
import re
import sys

CANDIDATES = [
    os.environ.get("ASTRBOT_SRC", ""),
    "/tmp/ab/src/astrbot",
    str(pathlib.Path.home() / "astrbot"),
]

SRC = next((pathlib.Path(p) for p in CANDIDATES if p and (pathlib.Path(p) / "core").is_dir()), None)
if SRC is None:
    print("SKIP 未找到 AstrBot 源码（设置 ASTRBOT_SRC 可启用）")
    sys.exit(0)

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


def read(rel):
    p = SRC / rel
    try:
        return p.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return ""


entities = read("core/provider/entities.py")
message = read("core/agent/message.py")
register = read("core/star/register/star_handler.py")
context = read("core/star/context.py")
stage = read("core/pipeline/process_stage/stage.py")
agent = read("core/astr_main_agent.py")
agent_input = read("core/agent_input.py")

check("ProviderRequest 存在", "class ProviderRequest" in entities)
for field in ("system_prompt", "contexts", "extra_user_content_parts", "func_tool"):
    check(f"ProviderRequest.{field}", re.search(rf"^\s+{field}\s*:", entities, re.M) is not None)

check("LLMResponse.usage", re.search(r"^\s+usage\s*:\s*TokenUsage", entities, re.M) is not None)
check("TokenUsage.input_cached", re.search(r"^\s+input_cached\s*:\s*int", entities, re.M) is not None)
check("TokenUsage.input_other", re.search(r"^\s+input_other\s*:\s*int", entities, re.M) is not None)

check("TextPart.mark_as_temp", "def mark_as_temp" in message)
check("mark_as_temp 不落历史", "_no_save" in message)

check("filter.command 支持 alias", "def register_command(" in register and "alias" in register)

check("Context.get_config", "def get_config" in context)

check("管线用 is_at_or_wake_command", "event.is_at_or_wake_command" in stage)
check("管线用 not event.call_llm", "not event.call_llm" in stage)

check("框架默认注入时间", "datetime_system_prompt" in agent or "datetime_system_prompt" in agent_input)
check("时间走 extra_user_content_parts", "extra_user_content_parts" in agent or "extra_user_content_parts" in agent_input)
check("框架时间文案可识别", "Current datetime" in agent or "Current datetime" in agent_input)

print(f"\n共 {len(fails)} 项失败")
sys.exit(1 if fails else 0)
