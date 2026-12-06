# -*- coding: utf-8 -*-
"""兼容 shim：本地嵌入已迁到 memgrow_core.localemb。"""
try:
    from .memgrow_core.localemb import *  # noqa: F401,F403
    from .memgrow_core import localemb as _impl
except ImportError:  # 允许 tests 里 `import localemb` 的顶层导入
    from memgrow_core.localemb import *  # noqa: F401,F403
    from memgrow_core import localemb as _impl
_lock = _impl._lock
_state = _impl._state
