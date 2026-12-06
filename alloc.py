# -*- coding: utf-8 -*-
"""兼容 shim：注入分配器已迁到 memgrow_core.alloc。"""
try:
    from .memgrow_core.alloc import *  # noqa: F401,F403
except ImportError:
    from memgrow_core.alloc import *  # noqa: F401,F403
