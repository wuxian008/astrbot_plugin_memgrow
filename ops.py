# -*- coding: utf-8 -*-
"""兼容 shim：后台任务/备份已迁到 memgrow_core.ops。"""
from .memgrow_core.ops import OpsMixin  # noqa: F401
