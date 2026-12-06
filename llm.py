# -*- coding: utf-8 -*-
"""兼容 shim：LLM/注入已迁到 memgrow_core.llm。"""
from .memgrow_core.llm import LlmMixin  # noqa: F401
