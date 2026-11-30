# -*- coding: utf-8 -*-
"""真实 astrbot 包冒烟：装了真实框架时跑导入与接口/存储回路，否则 SKIP。

不是启动整个 bot（AstrBot 没有官方无头入口），但验证：
- 关键 API 在当前框架版本里存在；
- 插件主模块能在真实 astrbot 包下导入；
- Store 读写回路可用。
CI 的 real-api job 会装依赖后运行：PYTHONPATH=astrbot-src python3 tests/test_real_api.py
"""

import importlib
import importlib.util
import os
import pathlib
import sys
import tempfile
import types

try:
    importlib.import_module("astrbot.api")   # 探测真实包是否存在
except Exception:
    print("SKIP 未安装真实 astrbot（CI real-api job 会装）")
    sys.exit(0)

fails = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + ((" | " + str(detail)) if detail and not ok else ""))
    if not ok:
        fails.append(name)


# ---- 关键接口存在性 ----
def probe(module, attr):
    m = importlib.import_module(module)
    try:
        return getattr(m, attr)
    except AttributeError:
        # filter 是子模块，只有被显式 import 后才挂在 astrbot.api.event 上
        return importlib.import_module(f"{module}.{attr}")


for name, module, attr in [
    ("filter", "astrbot.api.event", "filter"),
    ("AstrMessageEvent", "astrbot.api.event", "AstrMessageEvent"),
    ("ProviderRequest", "astrbot.api.provider", "ProviderRequest"),
    ("TextPart", "astrbot.core.agent.message", "TextPart"),
    ("StarTools", "astrbot.api.star", "StarTools"),
    ("star_handlers_registry", "astrbot.core.star.star_handler",
     "star_handlers_registry"),
]:
    try:
        probe(module, attr)
        check(f"接口存在: {name}", True)
    except Exception as e:  # noqa: BLE001
        check(f"接口存在: {name}", False, repr(e)[:120])

# ---- 插件主模块在真实包下可导入 + Store 回路 ----
ROOT = pathlib.Path(__file__).resolve().parent.parent
pkg = "memgrow_real_pkg"
m = types.ModuleType(pkg)
m.__path__ = [str(ROOT)]
m.__package__ = pkg
sys.modules[pkg] = m
try:
    cf = importlib.import_module(f"{pkg}.main")
    check("main.py 在真实 astrbot 下可导入", hasattr(cf, "CacheFirst"))
    st = cf.Store(os.path.join(tempfile.mkdtemp(), "real.db"))
    fid = st.add_fact("真实接口测试事实", "fact", "private", "t", "10001")
    rows = st.facts()
    check("Store 读写回路", fid is not None
          and any(r["text"] == "真实接口测试事实" for r in rows))
    st.conn.close()
except Exception as e:  # noqa: BLE001
    check("main.py 在真实 astrbot 下可导入", False, repr(e)[:200])

# ---- 真实对象级冒烟：真 ProviderRequest + 真 TextPart 跑注入管线 ----
try:
    RealPR = probe("astrbot.api.provider", "ProviderRequest")
    RealTP = probe("astrbot.core.agent.message", "TextPart")
    req = RealPR()
    if not hasattr(req, "extra_user_content_parts"):
        raise AttributeError("ProviderRequest 缺少 extra_user_content_parts")
    p_obj = cf.CacheFirst.__new__(cf.CacheFirst)
    p_obj._inj_fail = {}
    p_obj._alloc_skip = {}
    p_obj._stat = lambda *a, **k: None
    ok = p_obj._inject(req, "probe", "<probe>真实对象注入</probe>", stat=False)
    parts = list(req.extra_user_content_parts or [])
    check("真实 ProviderRequest+TextPart 注入管线",
          ok and len(parts) == 1 and "真实对象注入" in str(parts[0]))
except Exception as e:  # noqa: BLE001
    check("真实 ProviderRequest+TextPart 注入管线", False, repr(e)[:200])

print(f"\n共 {len(fails)} 项失败")
sys.exit(1 if fails else 0)
