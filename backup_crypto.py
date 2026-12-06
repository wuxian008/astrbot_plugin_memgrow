# -*- coding: utf-8 -*-
"""兼容 shim：备份加解密已迁到 memgrow_core.backup_crypto。"""
try:
    from .memgrow_core.backup_crypto import *  # noqa: F401,F403
    from .memgrow_core import backup_crypto as _impl
except ImportError:
    from memgrow_core.backup_crypto import *  # noqa: F401,F403
    from memgrow_core import backup_crypto as _impl
_encrypt_fallback = _impl._encrypt_fallback
