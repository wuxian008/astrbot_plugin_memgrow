#!/bin/sh
# 静态自检 + 框架接口 + 分配器 + 迁移脚本 + 集成测试 + FTS 召回
cd "$(dirname "$0")" || exit 1
python3 tools/check_residue.py || exit 1
python3 tests/check.py || exit 1
python3 tests/check_framework.py || exit 1
python3 tests/test_alloc.py || exit 1
python3 tests/test_migrate.py || exit 1
python3 tests/test_recall_fts.py || exit 1
python3 tests/test_migration_legacy.py || exit 1
python3 tests/test_core.py || exit 1
python3 tests/test_features.py || exit 1
python3 tests/test_commands_smoke.py || exit 1
python3 tests/bench_scale.py || exit 1
exec python3 tests/test_integration.py
