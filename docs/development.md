# 开发与发布

从 [main.py](../main.py) 的 `QbotPlugin` 开始。这里注册 AstrBot 指令和事件钩子，持有当前插件实例的状态。要改某项能力，先在对应目录里找实现。

## 代码导航

| 想修改的行为 | 入口 |
| --- | --- |
| 图片与模型报错 | [images.py](../qbot/context/images.py) 选择本轮携带的历史图片，[errors.py](../qbot/chat/errors.py) 生成简短的错误提示 |
| 指令与模型上下文 | [qbot/context/](../qbot/context/) 下的 `commands.py` 标记指令并识别引用，`history.py` 过滤原生群历史工具读取的记录 |
| 指令、菜单和状态页 | [qbot/commands/](../qbot/commands/) 生成当前会话的指令、分页内容与文字回复，[tavern_menus.py](../qbot/commands/tavern_menus.py) 定义酒馆指令表 |
| 跨平台图片菜单 | [qbot/menus/](../qbot/menus/) 负责排版、输出复核和图片消息。[browser.py](../qbot/browser.py) 与长文渲染共用 Chromium，逐次创建离线上下文 |
| 谁能操作 | [qbot/permissions.py](../qbot/permissions.py) 统一判断用户等级、平台和会话权限 |
| 选择模型、设置思考等级、限制私聊任务创建 | [qbot/chat/](../qbot/chat/) 下的 `models.py`、`effort.py`、`effort_catalog.py` 和 `tasks.py` |
| 搜索、统计与图片发送 | [magpie.py](../qbot/chat/magpie.py) 适配 MCP，[image_models.py](../qbot/chat/image_models.py) 处理会话的生图偏好，[pictures.py](../qbot/chat/pictures.py) 核验图片并管理临时文件。部署见 [Magpie 工具](magpie.md) |
| 公网下载与附件 | [web.py](../qbot/chat/web.py) 校验地址和切换线路，[pages.py](../qbot/chat/pages.py) 提取正文，[attachments.py](../qbot/chat/attachments.py) 预取附件并调用原生发送工具 |
| 角色的加载与可见性 | [qbot/roles/](../qbot/roles/) 下的 `persona.py` 解析角色卡，`access.py` 校验规则，`sessions.py` 保存选择 |
| 角色与资料导入 | [import_v3.py](../scripts/import_v3.py) 负责预览与安装，[card_input.py](../scripts/card_input.py) 提取文本，[project_input.py](../scripts/project_input.py) 校验资料 ZIP，[library.py](../qbot/tavern/library.py) 限制授权范围 |
| 酒馆与世界书 | [runtime.py](../qbot/tavern/runtime.py) 编排请求，[prompt.py](../qbot/tavern/prompt.py) 统一分配预算，[book_vectors.py](../qbot/tavern/book_vectors.py) 获取可选的语义分数，[worldbook.py](../qbot/tavern/worldbook.py) 执行触发与计时规则 |
| 剧情与记忆 | [指令](../qbot/commands/tavern.py) 和 [stories.py](../qbot/tavern/stories.py) 操作原生对话，[journal.py](../qbot/tavern/journal.py) 管理版本与命名存档，[jobs.py](../qbot/tavern/jobs.py) 管理后台任务 |
| 角色的素材、存档和技能 | [tools.py](../qbot/roles/tools.py) 读取素材，[state.py](../qbot/roles/state.py) 与 [store.py](../qbot/roles/store.py) 管理存档，[skills.py](../qbot/roles/skills.py) 选择清单 |
| QQ 回复与群消息投递 | [qbot/qq/](../qbot/qq/) 下的 `policy.py` 判断是否转图，`mathtext.py` 识别公式，`markup.py` 转换 Markdown，`card.py` 调用 Chromium，`card.css` 和 `layout.js` 负责样式与分页，`replies.py` 处理消息，`waiting.py` 处理等待提示，`scenes.py` 恢复群场景 |

[roles/](../roles/) 存放随插件公开分发的角色卡，和 [qbot/roles/](../qbot/roles/) 中的 Python 代码分开管理。要调整助手的表达风格，直接看 [助手提示词](../roles/assistant/prompts/)。私有角色安装与公开导出见[角色指南](roles.md)。

## 一条消息经过哪些步骤

1. AstrBot 识别发送者和会话。匹配指令时，插件校验权限，直接返回指令结果。帮助和状态查询不会发起模型请求。
2. 普通对话由 `prepare_qq_reply` 选出可访问的角色。QQ 和 Telegram 在 AstrBot 读取历史前按会话选中角色对应的对话。角色可以指定模型提供商和 Skill 清单，设置仅作用于本轮消息。
3. AstrBot 组装请求。Qbot 限制私聊定时任务，注入角色提示词、可用工具和存档摘要，再为最终模型选择思考等级。
4. QQ 回复按角色设置保留文字或转成长图。主动消息在原生发送工具调用前应用同一规则。实际投递由 AstrBot 和 QQ 平台完成。

在 [AstrBot 4.30.5 的等待钩子](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.5/astrbot/core/agent_input.py#L418-L449)中使用 [ConversationManager](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.5/astrbot/core/conversation_mgr.py#L280-L332) 选中对话。角色标识沿用 `role_v1_` 键。`role_chats_v1_` 以会话来源摘要为后缀，按平台、实例、机器人和会话验证归属，保存当前角色、各角色最近对话、剧情名称、撤销目标和近期指令回执。旧绑定在首次路由时补充归属信息。

请求阶段再次核对权限、选角、原生对话和记忆版本。同一事件中内容和版本都不变的重试可复用检索结果。写作指导和世界书按位置进入系统提示，或以 `_no_save` 临时消息插入 `req.contexts`。重试先撤销上次插入。压缩、分支和读档都保留原始对话。持久数据的边界见[保存与恢复](tavern.md#保存位置与恢复)。

升级宿主时复测指令、等待钩子、原生历史读取和模型请求钩子的先后顺序。停用插件或回滚到不支持 V3 的版本前，先在使用过 V3 的会话切回助手并确认当前对话。旧版不会识别新绑定，AstrBot 本身仍会保留选中的历史。

### 思考档位

[档位查询](../qbot/chat/effort_catalog.py)仅用于来源 ID 为 `magpie` 的聊天模型。AstrBot 的 `get_models()` 只返回 ID，因此插件复用来源的 API 地址、当前密钥、请求头和代理，按需读取 [Magpie 的 `GET /v1/models`](https://github.com/yetone/magpie/blob/v0.1.7867/docs/integrating.md)。按完整模型 ID 匹配 `reasoning_levels` 或 `supported_reasoning_levels[].effort`，只接受[网关支持的档位后缀](https://github.com/yetone/magpie/blob/v0.1.7867/internal/provider/groupeffort.go)。模型是否出现在 `/model` 中仍由 AstrBot 控制。

同一来源和凭据的并发查询共用一次读取。列表在内存里缓存 5 分钟，新模型未命中时，距上次成功读取满 15 秒可提前刷新。请求限时 3 秒，失败后 30 秒内不重复请求。网络故障时旧列表最多使用到上次成功读取后 1 小时，401 或 403 会立即丢弃该缓存。

[档位选择](../qbot/chat/effort.py)使用 AstrBot 会话标识的 SHA-256 摘要作为偏好键。只在本次聊天请求的模型 ID 上追加档位，不修改共享提供商、联网搜索设置或开发任务。升级 Magpie 后，用 `test_effort_catalog.py` 和 `test_effort.py` 复测列表格式、缓存隔离、切换和恢复默认。

### 聊天图片与错误提示

[图片数量与提示规则](commands.md#聊天图片与错误提示)适用于 QQ 和 Telegram。AstrBot 在请求钩子结束后才追加本轮消息。Qbot 从 `image_urls` 和 `extra_user_content_parts` 统计本轮图片，按时间倒序在 `contexts` 中分配余量，保留消息顺序、工具调用关联和临时标记。AstrBot 保存模型对话时可能会沿用省略标记。

等待和请求钩子为事件设置 `persona_custom_error_message`，避免 AstrBot 选择人设时重置默认提示。结束钩子按失败原因选择文案，保留原始诊断。升级 AstrBot 后运行 `test_reply_hooks.py`，核对追加本轮消息的时机，以及 [present_turn](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.5/astrbot/core/agent_output.py) 对流式和普通失败回执的处理。

### 清空上下文

Qbot 注册 `/reset` 和别名 `/clear`，由 `Permissions.can_clear_context` 校验身份和当前会话，通过 `Context.get_registered_star("builtin_commands")` 调用内置插件的 `reset`。升级 AstrBot 后，运行 `test_permissions.py` 复测当前会话的停止、清空和回执，并检查群聊上下文清理标记。

部署后在 AstrBot 的指令管理中只停用 `builtin_commands` 的 `reset` 指令，保留内置插件本身和 Qbot 的 `reset`。两者都启用时，原生权限检查可能先拦截高级用户的 `/reset`。停用 Qbot 或回滚到不含此指令的版本时，重新启用原生 `reset`。

### 群历史兼容性

AstrBot 将匹配结果放入 `handlers_parsed_params`，群消息入库后写入 `_current_platform_message_history_id`。Qbot 通过插件 KV 按平台实例和会话保存指令记录 ID，数量受群历史上限约束，查询时清理超出保留窗口的旧 ID。历史查询通过当前请求的工具副本读取过滤后的消息，沿用 AstrBot 的鉴权、搜索和分页。

升级 AstrBot 后验证原生群消息监听器先于标记钩子执行，检查上述事件字段、可用指令列表、引用文本格式及 `get_group_message_history` 的读取接口。用 `test_command_context.py` 核对 CSV 表头、分页尾注、按 ID 展开、空结果和原始记录。

## 验证

在仓库根目录执行。基础检查需要 Linux、Python 3.12+、Git、Bash 和 SQLite。

```sh
bash scripts/setup.sh
.venv/bin/python -m unittest discover -s tests -v
```

`setup.sh` 检查虚拟环境和 SQLite。没有 AstrBot 或渲染依赖时，相应用例会跳过。发布前应在带有 AstrBot、QQ 适配器和[长图依赖](qq.md#排版和依赖)的隔离环境中再次运行完整测试，核对跳过项。

| 改动 | 优先检查 |
| --- | --- |
| 指令和权限 | `test_menus.py`、`test_permissions.py`、`test_effort*.py`、`test_private_tasks.py` |
| 角色和存档 | `test_cards.py`、`test_role_*.py`、`test_resources.py`、`test_state_tools.py` |
| 酒馆 | `test_tavern*.py` 覆盖多格式导入、授权、世界书计时与预算、检索降级、记忆、存档、旧数据兼容、撤权和任务重载。原生指令和会话测试使用隔离的 AstrBot SQLite 数据库 |
| 公网访问与媒体 | `test_public_web.py`、`test_magpie.py`、`test_reply_hooks.py`、`test_illustrations.py` |
| QQ 消息与长图 | `test_qq_group_scene.py`、`test_reply_*.py`、`test_mathtext.py`、`test_astrbot.py` |
| 目录与发行包 | `test_package.py`、`test_publish_roles.py`、`test_codex_*.py` |

[测试](../tests/) 使用临时目录、虚构事件和模拟发送接口。图片菜单测试覆盖原生指令与回复处理、权限变化、离线渲染和图片文件清理。安装对应适配器后，可检查 QQ、Telegram 和 Discord 对同一张 PNG 的处理。测试不调用真实模型或向平台发送消息，真实平台投递需另行验证。

## 打包与回滚

版本号以 [metadata.yaml](../metadata.yaml) 为准。新增、移动或移除运行文件时更新[插件文件清单](../scripts/plugin-files.txt)。打包脚本从指定附注标签读取源码和清单，未提交的改动不会进入 ZIP。

```sh
tag=$(git describe --abbrev=0 --match 'v[0-9]*')
bash scripts/package.sh "$tag"
bash scripts/package.sh "$tag" --importer
```

独立导入包包含标准库脚本、角色校验依赖、公开助手和[虚构资料示例](../examples/tavern/)。请在空目录解压，运行 `python3 scripts/import_v3.py --help`。升级前先停写并备份插件数据、AstrBot 对话与插件 KV。

标准包包含白瓷蓝、朱墨笺、松间手记和公文版。需要一并打包公文字体时，在仓库外准备仿宋_GB2312（`fs.ttf`）、方正小标宋简体（`fz.ttf`）和楷体_GB2312（`kai.ttf`）。使用前核实字体授权，字体不适用本项目的 MIT 许可证。[字库来源及使用说明](https://github.com/DoveOutland/Common-Chinese-office-fonts-font-library-)。

```sh
QBOT_FONT_DIR=/path/to/fonts bash scripts/package.sh "$tag"
```

脚本按标签内的 [SHA-256 清单](../scripts/qq-fonts.sha256) 校验这三份文件，生成 `dist/<标签>/with-fonts/astrbot_plugin_qbot.zip`。插件只为自己的 Chromium 进程加载包内的 `qbot/qq/fonts/`。回滚带字体的版本时同样指定字体目录。

### 热加载时机

已获上线授权、核对远端标签和发布包并确认可回滚后，优先热加载 Qbot。无需等待全部会话结束，新会话和追问也不推迟更新。

热加载期间，AstrBot 仍可接收消息。已开始的请求可能继续使用旧版工具。重载完成后，用新请求验证新版行为。

核对脚本输出的提交、文件清单和 SHA-256。首次安装见[项目首页](../README.md#安装)。手动更新或回滚时，用目标标签的包完整替换插件代码目录，避免新旧模块混用。保留 AstrBot 的插件配置和数据目录，仅重载 Qbot，再确认版本、指令、插件日志和 `/状态`。

若启用了 [Codex 宿主机服务](../deploy/README.md)，还要确认源码快照包含所有插件模块，权限入口仍受保护。服务脚本在插件 ZIP 之外独立安装。

[项目首页](../README.md) · [开发规范与发布流程](../AGENTS.md#8-版本发布与回滚)
