# 从 lite 插件迁移到记忆养成

本插件的功能覆盖了同作者的 4 个 lite 插件。**不要同时启用**：它们与本插件有 15 条同名指令，会双份注入、双份模型调用、同名指令各回一次。插件会在启动日志和 `/cf_check` 里检测共存的 lite 插件并提示。

`web_search_lite` 和 `proactive_lite` 不再冲突：本插件 2.0 已删除搜索和主动消息，这两个 lite 可以单独继续用。

## 一键脚本（推荐）

在 AstrBot 根目录执行：

```sh
# 1. 预演：只打印计划，不写任何文件
python3 data/plugins/astrbot_plugin_memgrow/tools/migrate_lite.py

# 2. 确认后执行
python3 data/plugins/astrbot_plugin_memgrow/tools/migrate_lite.py --apply
```

- 默认 dry-run，只有 `--apply` 才写；**不会删除或修改 lite 源数据**。
- 产物在 `data/plugin_data/astrbot_plugin_memgrow/migrate/`：`facts_import.txt`、`persona_patch.txt`、`report.json`。
- 日记只复制 `YYYY-MM-DD.md`；`YYYY-MM-DD-群.md` 在报告里列出，不静默丢。
- 重复执行幂等：同名日记不覆盖；事实清单可重复生成，导入命令自己去重。

## 数据在哪

| lite 插件 | 数据位置（相对 AstrBot 根目录） | 本插件对应位置 |
|---|---|---|
| `astrbot_plugin_diary_lite` | `data/plugins/astrbot_plugin_diary_lite/diaries/*.md` | `data/plugin_data/astrbot_plugin_memgrow/diaries/` |
| `astrbot_plugin_evo_lite` | `data/plugins/astrbot_plugin_evo_lite/facts.json` | `memory.db` 的 facts 表 |
| `astrbot_plugin_persona_stabilizer` | `data/plugins/astrbot_plugin_persona_stabilizer/state.json` 的 `patch` | 人格补丁（`/persona_apply`） |
| `astrbot_plugin_chat_in_lite` | `data/plugins/astrbot_plugin_chat_in_lite/state.json` | 只有运行状态，无需迁移 |

本插件的数据目录是 `data/plugin_data/astrbot_plugin_memgrow/`（`StarTools.get_data_dir`），里面有 `memory.db`、`state.json`、`diaries/`、`logs/`。

## 迁移步骤

1. 后台停用 4 个 lite 插件（不要卸载，先留数据）。
2. 安装本插件，填 `owner_ids`，发 `/cf_check` 确认没有冲突项。
3. **日记**：把 lite 的 `diaries/*.md` 复制过来，不覆盖同名文件：
   ```sh
   cp -n 旧目录/diaries/*.md 新目录/diaries/
   ```
4. **事实**：lite 的 `facts.json` 里是 `{"facts": [{"text": ...}, ...]}`。先生成清单：
   ```sh
   python3 -c "import json;print('\n'.join(x['text'] for x in json.load(open('facts.json'))['facts']))"
   ```
   把输出贴到私聊里，前一行加 `/memory_import` 发送（每行一条，重复的会自动跳过）。
5. **人格**：打开 lite 的 `state.json`，把 `patch` 字段的内容用 `/persona_apply 文本` 重新应用；版本历史不迁移。
6. **接话**：没有值得迁的数据，按需 `/cf_set chatin_enable on` 并配群白名单；主动消息和搜索已不在本插件里，对应的 lite 插件可继续单独使用。
7. 确认日记、`/memory`、人格都正常后，再删除 lite 插件目录和它们的旧数据。

## 注意

- lite 的 `facts.json` 是裸文本，导进来是 `kind=imported`，不会被自动 pin；想长期保留的用 `/memory_pin 关键词`。
- lite 的群聊日记文件名带群标识（`日期-群.md`），脚本**不会复制**它们，只在报告里列出；本插件 `/diary` 会找 `日期.md` 或 `日期-私聊.md`，群日记由本插件自己按 `日期-群.md` 生成。要保留 lite 的群日记，请手动复制。
- 迁移不会删除任何 lite 数据，删除是不可逆的最后一步。

## 从旧 id（cache_first）升级到 memgrow

2.3.0 起插件 id 改为 `astrbot_plugin_memgrow`。**2.3.2 起插件不再内置任何存档迁移代码**，
需要搬旧数据请手动操作（旧的 cache_first 数据目录保留在原处，不会自动复制）：
1. 停 AstrBot；
2. `cp -r data/plugin_data/astrbot_plugin_cache_first data/plugin_data/astrbot_plugin_memgrow`
3. `cp data/config/astrbot_plugin_cache_first_config.json data/config/astrbot_plugin_memgrow_config.json`
4. 启动后 `/cf_status` 核对事实数。

