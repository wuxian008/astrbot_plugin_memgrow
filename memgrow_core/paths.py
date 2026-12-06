# -*- coding: utf-8 -*-
"""路径常量：data 目录可在运行时切换（_migrate_data_dir 会改 P.data）。"""
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
data = os.path.join(BASE, "data")
log = os.path.join(data, "logs")
diary = os.path.join(data, "diaries")
state = os.path.join(data, "state.json")
facts = os.path.join(data, "facts.json")
candidate = os.path.join(data, "persona_candidate.txt")
