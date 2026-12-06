# B 重构进度（本地 refactor 分支，0.1.72-test）

> 不推送、不发市场；此文件只用于记录边界和下一步。

## 已经完成

- 新增 `memgrow_core/`，不 import AstrBot：
  - `base.py`：常量、`_Err`、文本工具
  - `paths.py` / `localemb.py` / `backup_crypto.py`
  - `store.py` / `memory.py` / `persona.py` / `diary.py`
  - `selfmem.py` / `mood.py` / `state.py`
  - `alloc.py` / `contracts.py`（TurnInput / ReplyRecord / CoreHost）
  - `llm.py` / `ops.py`（AstrBot 类型改成宿主回调）
- 根目录同名文件保留为兼容 shim；`main.py` / `admin.py` 已改为直接依赖 `memgrow_core`。
- `tests/test_core.py`：不装 AstrBot，直接导入核心并跑 Store/契约冒烟。
- 现有全套测试仍通过。

## 仍是适配层

- `main.py`：AstrBot 事件/hook/命令注册
- `admin.py`：命令与面板 API
- `chat.py`：群聊接话/发送
- `gate.py`：权限/体检
- `ops.py`：后台任务/备份打包（依赖 `Comp`/`MessageChain`）
- `llm.py`：Provider/注入（依赖 `TextPart`）
- `core.py`：AstrBot 类型与 PRESETS 的适配层
- `alloc.py`：分配器（被 `core.py` 动态加载）

## 核心仍然需要的 Host 约定

核心 mixin 仍通过 `self` 使用：

```text
cfg, store, facts, _llm, _task_provider, _spawn,
_inject, _t, _msg_text, _sender, _group_id,
_mood_*, _save_state, _schedule_status_write
```

这些是**宿主协议**，不是 AstrBot import；下一步是把它们抽成 Protocol/显式依赖，而不是继续依赖 `self`。

## 已加的影子层

- `main._remember_turn_input()`：event/req → `TurnInput`，只记录，不改变注入/写入行为
- `tests/test_integration.py` 增加私聊/群聊归一化断言

## 记忆来源/核对（本阶段追加）

- `facts` 新增 `speaker/quote/turn_id/verified`，旧库自动 ALTER。
- 进化/日记新事实带 `speaker=user`、`quote`、`verified`；手动事实视为已验证。
- 自动归档改为按 `last_hit`（无命中则 `ts`）判断。
- `tests/test_core.py` 覆盖来源字段与归档语义。
- 日记/摘要派生事实默认 `verified=0`；只有回原文匹配的进化事实才算已核对。
- P1“逐条回原文对账任务”仍未做。

## 下一步

1. 为 `memgrow_core` 定义 `Host` Protocol 和 `TurnInput`/`ReplyRecord`。
2. 把 `ops.py` / `llm.py` 的 AstrBot 类型改成回调/适配器注入。
3. 把 `main.py` 的 hook 只保留翻译，调用核心服务。
4. 加 4.29/4.30 语义 golden tests。
5. 全部稳定后再合并 `main`、升 0.2.0、发布。
