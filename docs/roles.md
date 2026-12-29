# 角色与会话

Qbot 自带 [助手](../roles/assistant/role.toml)，安装后即可使用。只想切换已有角色时，直接在目标会话发送 `/角色列表`，用 `/切换角色 标识` 选择，再用 `/当前角色` 确认。

角色数据放在仓库外。可直接导入 V3 JSON，也可以自行维护 Markdown 模块。**谁能在聊天中使用角色**由 `access.toml` 决定。**哪些 Markdown 文件可以进入公开仓库**由 `publish.toml` 决定。导入的 V3 卡始终留在私有数据目录。

[导入 V3](#导入-v3-角色卡) · [Markdown 建卡](#创建第一个角色) · [整库安装](#安装到插件数据目录) · [可见性](#控制角色可见性) · [素材](#按需读取素材) · [存档](#保存角色进度) · [Skill](#按角色选择-astrbot-skill) · [公开导出](#可选的公开导出)

## 导入 V3 角色卡

准备好 Linux、Python 3.12+ 和已存在的插件数据目录。使用与插件同版本的 Qbot 源码，在仓库根目录运行[导入脚本](../scripts/import_v3.py)。脚本只依赖标准库，不随插件 ZIP 分发。聊天指令只接受角色标识，文件、路径和网址都不能在聊天中导入。

假设已有一份 `ferry.v3.json`，可以先预览将导入的标识、可选开场、世界书条目数和兼容性提示。确认后再执行第二条命令。

```sh
PLUGIN_DATA=/path/to/astrbot/data/plugin_data/astrbot_plugin_qbot
CARD=/path/to/cards/ferry.v3.json
python3 scripts/import_v3.py "$PLUGIN_DATA" "$CARD"
python3 scripts/import_v3.py "$PLUGIN_DATA" "$CARD" --apply
```

在已接入 AstrBot 的 QQ 官方机器人（含 Webhook）和 Telegram 分别用管理员账号私聊。发送 `/角色列表`，再发 `/切换角色 ferry`。若有多个开场，可用 `/切换角色 ferry 2` 另开一局。普通聊天沿用 AstrBot 当前配置的模型。若只需要卡内人设，将 AstrBot 人格设为「无」，避免再叠加一份设定或开场。

- **标识**从文件名去掉 `.v3.json` 或 `.json` 得到，以小写字母开头，仅含小写字母、数字、短横线和下划线，最多 64 个字符。可用 `"ferry-v3=$CARD"` 指定独立标识，适合中文文件名或已有同名 Markdown 角色的情况。内置角色和 Markdown 角色不会被覆盖。
- **权限**沿用同标识的已有规则，包括停用规则。没有规则的新角色限 QQ 和 Telegram 的管理员私聊，默认工具白名单为空。更改用户、群、工具或模型时使用下文的整库安装流程。卡内文字和扩展都不能授予权限。
- **增量更新**可以在同一命令中传多张卡，整批验证通过才替换。文件内容相同则跳过，更新同名 V3 卡须显式加 `--replace`。保留原有配置、其他角色和历史。只将同一角色的新版覆盖到原标识，独立故事可用新标识。
- **移到其他前端**直接取用原文件或 `library/roles/ferry/card.v3.json`。导入按字节原样保留 JSON，包含作者备注等非提示字段。分享前检查原卡。会话、权限、模型和工具配置不写回卡中。

### 文本卡支持范围

| 内容 | Qbot 的处理 |
| --- | --- |
| [Character Card V3](https://github.com/kwaroran/character-card-spec-v3/blob/f3a86af019fbd99f788f7a1155f399655b34ab35/SPEC_V3.md#L63-L115) | UTF-8 JSON，最多 1 MiB，`spec = chara_card_v3`、`spec_version = 3.0`。加载名称、描述、性格、场景，单次替换 `{{char}}` 和 `{{user}}`。昵称为空时用「用户」 |
| 开场与示例 | 先取非空 `first_mes`，再按顺序取 `alternate_greetings`。只把选定的开场作为一条助手消息写入新对话。`mes_example` 作为带标签的示例文本放入本轮系统提示 |
| 卡内 `character_book` | 处理启用的常驻条目或普通子串关键词。按 `case_sensitive` 区分大小写。`selective=true` 默认需主、次关键词各命中一个，支持 `extensions.selectiveLogic` 的 0 至 3 四种条件 |
| 窗口与持续 | 本次输入计入深度。条目 `extensions.scan_depth` 优先于全书深度，均缺省时看最近 4 条。按用户和助手消息数计算 `extensions.sticky`，含触发消息，有效期内重复命中不续期。工具、示例、系统消息和其他世界书正文不参加扫描 |
| 顺序与预算 | 已持续生效的条目、常驻条目优先，此后优先保留 `insertion_order` 较大的条目。按 `before_char` 或 `after_char` 位置从小到大排列。`token_budget` 缺省或为 0 时不限。预算按连续 ASCII 每 4 个字符约 1 个 token、其他字符各约 1 个估算，仅约束世界书正文 |
| 兼容限制 | 只读文本 JSON。保留但不启用 `system_prompt`、`post_history_instructions`、群专用开场、资源和脚本。正则关键词、递归扫描、非零延迟或冷却、不支持的插入位置会导致验证失败。其他前端的扩展可能只保留原文 |

持续时间对照 [SillyTavern 1.20.1 的计时规则](https://github.com/SillyTavern/SillyTavern/blob/591f1ebe607ef8939317be695b4c6235b98ae4fc/public/scripts/world-info.js#L614-L659)。例如，用户触发后，下一条助手回复和下一条用户消息已过去两条。此时 `sticky=2` 已到期，`sticky=3` 仍生效。到期后若关键词仍在扫描窗口内，可以再次触发。Qbot 从当前可见对话重建条件，清空、裁剪或编辑历史会影响结果。

### 在整库中维护 V3 卡

若平时使用 `install_roles.py`，请将新增角色目录和对应访问规则也纳入仓库外的完整角色源目录。首次建立源目录时，可将已验证的 `library/` 复制到独立目录后再编辑。后续整库安装会移除源目录中缺少的角色。不要手工修改已安装的快照或其校验文件。

每个 V3 角色目录由 `card.v3.json` 与下面的 `role.toml` 组成。访问规则与 Markdown 角色共用。无需为两个平台各维护一份。

```toml
id = "ferry"
format = "chara_card_v3"

[tools]
enable = []
```

## 创建第一个角色

下面创建一位虚构的博物馆讲解员，只允许 AstrBot 管理员在 QQ 和 Telegram 私聊中试用。准备一个独立的角色源目录，至少包含三个文件。

```text
角色源目录/
├── access.toml
└── roles/
    └── museum/
        ├── role.toml
        └── prompts/
            └── identity.md
```

**`roles/museum/role.toml`** 定义标识、显示名称和提示词的加载顺序。

```toml
id = "museum"
name = "博物馆讲解员"
modules = ["identity"]
```

**`roles/museum/prompts/identity.md`** 写明角色要怎样回答问题。

```markdown
你是云海博物馆的讲解员。先回答参观者的问题，再指出一处值得观察的细节。
涉及馆内路线时优先查阅可用的展厅地图。资料不足时请说明缺少什么，不要猜测。
```

**`access.toml`** 启用这张卡，并限定试用范围。

```toml
[roles.museum]
enabled = true
visibility = "private"
platforms = ["qq", "telegram"]
```

## 安装到插件数据目录

在 Qbot 仓库根目录执行命令。将示例路径替换为角色源目录和宿主机上已存在、可写的插件数据目录。两者不能互相包含。

**安装会替换整个 `library/`。** 如果已有其他角色，先把示例合入完整的角色源目录。仍使用 `active.toml` 的旧安装仅在没有 `library/` 且会话未指定角色时读取旧人设和 `settings.toml`。首次安装前，先将需保留的旧人设转为角色卡。

```sh
SOURCE=/path/to/role-source
PLUGIN_DATA=/path/to/astrbot/data/plugin_data/astrbot_plugin_qbot
python3 scripts/install_roles.py "$SOURCE" "$PLUGIN_DATA"
```

验证通过后，在同一个终端执行安装。

```sh
python3 scripts/install_roles.py "$SOURCE" "$PLUGIN_DATA" --apply
```

[安装脚本](../scripts/install_roles.py) 在 Linux 上一次替换完整目录，只安装全局设置、访问规则、全部角色卡及卡中声明的提示词和素材。Git 元数据、公开名单和其他文件留在源目录。再次安装时，脚本会拒绝覆盖被手工修改或未经脚本管理的目录。

以后只编辑源文件，重新验证并安装即可。新配置从下一条消息生效，无需重启。源目录可以单独用 Git 管理，密钥、聊天记录、数据库和运行存档均应留在版本库之外。

## 切换与验证

用 AstrBot 管理员账号私聊机器人，按顺序验证刚安装的角色。

| 指令 | 预期结果 |
| --- | --- |
| `/角色列表` | 可见 `museum（博物馆讲解员）` |
| `/切换角色 museum` | 当前私聊选中讲解员 |
| `/当前角色` | 显示实际生效的讲解员 |
| `/切换角色 默认` | 恢复跟随全局默认角色，初始为 `assistant` |

`/切换角色 assistant` 会固定使用助手，之后修改全局默认值不会改变这项选择。若要检查模型和工具，可发送 `/状态`。更多指令见[指令与权限](commands.md)。

| 会话 | 谁可以切换 | 选择保存在哪个范围 |
| --- | --- | --- |
| 私聊 | Qbot 高级用户和 AstrBot 管理员 | 同一平台实例下的当前用户 |
| 群聊 | AstrBot 管理员 | 同一平台实例下的当前群，全群共用 |

Qbot 先检查身份和角色可用性，再将选择写入 AstrBot 插件键值存储。插件重载或服务重启后，选择仍有效。全程只使用 Markdown 角色时，角色切换沿用当前 AstrBot 对话。

首次使用 V3 角色时，Qbot 保存原角色的对话标识。此后每个角色分别关联该会话中的一条 AstrBot 对话，切回原角色会恢复其最近一次对话。只记录标识，消息历史由 AstrBot 保存。两个平台、不同机器人实例、群与私聊互相独立。若 AstrBot 开启群内按成员隔离，角色选择全群共享，各成员仍有自己的历史。

带编号切换保留旧对话，改为关联新对话。使用 `/clear` 只清空当前对话，重新选择开场请用编号。使用 AstrBot 的 `/new` 后，下一条普通消息会沿用空对话。手工选中其他有内容的对话不会自动将它与当前角色绑定。角色存档与对话分开，另开对话不会自动清除已启用的存档。

## 控制角色可见性

新角色默认关闭。只有 `assistant` 在没有规则时默认可用。升级已有角色库时，给需要继续使用的角色补齐规则，再重新安装。

| `visibility` | 指定平台上能用该角色的会话 |
| --- | --- |
| `private` | 管理员私聊和 `users` 名单内的私聊。省略名单时仅管理员，不能指定群 |
| `restricted` | 仅 `users` 指定的私聊和 `groups` 指定的群。管理员同样受名单限制 |
| `public` | 全部会话。不要再填写用户或群名单 |

要把讲解员开放给指定私聊和群，可将原来的 `[roles.museum]` 整段替换为以下规则，并填入实际标识。

```toml
[roles.museum]
enabled = true
visibility = "restricted"
platforms = ["qq", "telegram"]
users = ["telegram_main:123456"]
groups = ["qq_main:example_group"]
```

- `platforms` 填平台类型。QQ 官方 WebSocket 和 Webhook 都写 `qq`，Telegram 写 `telegram`。启用角色时至少填一项。
- `users` 和 `groups` 分别填写 `平台实例ID:用户ID` 和 `平台实例ID:群ID`。名单只决定可见性，不授予切换权限。自动唤醒事件只能用公开角色。
- 列表仅展示当前可见的角色。切换到隐藏角色和不存在的角色会得到相同提示。管理员也不能绕过平台限制或停用设置。

每条新消息都会重新检查权限。已选角色不可访问时，依次尝试当前允许的默认角色和 `assistant`。两者都不可用时，Qbot 不注入人设。原选择和历史消息仍然保留。

同一标识优先读取 `library/roles/` 下的卡，缺少该角色时才读取插件自带的 `roles/`。本地卡损坏时，Qbot 保留框架原有提示，不混用内置模块或改用其他角色。错误日志不包含提示词正文和私有路径。

## 扩展角色卡

要给讲解员添加展厅地图和进度存档，先在 `roles/museum/resources/exhibits/map.md` 中写入一段示例路线，例如「从入口向左经过中庭，第一间展厅是陶器厅。」再用下方内容替换 `roles/museum/role.toml`，重新验证并安装。

```toml
id = "museum"
name = "博物馆讲解员"
modules = ["identity"]
resources = ["exhibits/map.md"]

[features]
qq_reply_policy = false
role_state = true

[tools]
enable = ["qbot_read_resource", "qbot_read_state", "qbot_save_state"]
disable = []
```

这个示例仅保留素材和存档工具。要继续使用其他可用工具，可删掉整个 `[tools]` 段。

### 字段与默认值

角色源目录根部可放置 `config.toml`。用 `default_role = "assistant"` 指定默认角色，也可设置与角色卡相同的 `[features]`、`[tools]` 和 `[model]` 字段。每个字段依次采用角色卡、全局配置、系统默认值，数组整体替换。

| 字段 | 用法与限制 |
| --- | --- |
| `id` | 必填，与角色目录同名。标识和模块名均以小写英文字母开头，只含小写英文字母、数字、下划线和连字符，最多 64 个字符 |
| `name` | 可选显示名，非空白，最多 64 个可打印字符 |
| `modules` | 必填，按顺序列出 1 至 16 个不重复的模块名，省略 `.md`。每个 `prompts/` 文件须有正文，合计最多 1 MiB |
| `resources` | 最多 128 个不重复的素材路径，相对于角色的 `resources/` 目录 |
| `features.qq_reply_policy` | 布尔值，控制 [QQ 回复与长图](qq.md)。助手默认开启，其他角色默认关闭 |
| `features.role_state` | 布尔值，控制角色存档，默认关闭 |
| `tools.enable` 和 `tools.disable` | 每项最多列出 128 个互不重复的工具名。每个名称长 1 至 128 个字符，可用英文字母、数字及 `_ . : -` |
| `model.provider` | AstrBot 中已启用的聊天提供商 ID |
| `model.model` | 上游模型名。两个模型字段各限 1 至 160 个可打印字符，首尾不留空白 |

省略 `enable` 时继承上层设置，设为 `[]` 时关闭全部工具。`disable` 优先排除。工具筛选不能提升用户权限，禁用 `send_message_to_user` 会影响原生定时投递。提供商自带的搜索由上游管理。

模型字段可以独立省略。默认沿用 AstrBot 和上游路由，图片处理及故障回退遵循框架设置。

配置和正文使用 UTF-8。`role.toml` 和 `config.toml` 各限 16 KiB，`access.toml` 和 `publish.toml` 各限 64 KiB。不要添加未定义字段、重复名单项、符号链接或多重硬链接。

### 按需读取素材

每次模型请求都会加载全部提示词模块，实际长度还受上下文窗口和网关限制。地图、展品目录等长资料适合放入 `resources/`。声明素材并允许 `qbot_read_resource` 后，模型才能按需读取。

- 每份素材须为 UTF-8 的 `.md` 或 `.txt` 文件，最多 1 MiB，可放在最多 7 层子目录中。每级目录名和文件主名最多 64 个字符，仅使用英文字母、数字、下划线或连字符，首字符不能是连字符。禁止路径越界。
- 默认每次读取 8,000 个字符，最多 16,000 个。传入 `keyword` 可以定位首次精确匹配。续读时省略 `keyword`，传入上次返回的下一个 `offset`。

### 保存角色进度

`role_state = true` 且允许 `qbot_read_state` 时启用存档。还要允许 `qbot_save_state` 才能写入。讲解员可以用 `state` 保存当前展厅和进度，用其他键记录参观过的展品。切换角色不会清空存档。模型决定何时写入，只有工具返回成功才算保存。

存档按角色、平台、机器人实例和会话隔离。自动唤醒不能读写存档。素材和存档工具执行前都会重新核验本次请求、角色和访问权限。

| 范围 | 谁的进度 |
| --- | --- |
| `session` | 私聊归当前用户，群聊全群共享 |
| `member` | 当前会话中的发言者，仅限私聊或已启用成员会话隔离的群。群内回复仍对全群可见 |

每轮请求按可用范围附上 `state` 的前 1,200 字和最近三条记录各前 240 字。按 `key` 可读完整记录，省略 `key` 可按关键词分页查找快照以外的记录，每页五条。键名最多 64 个字符，单条正文最多 8 KiB。新建时 `revision` 填 0，更新时提交读到的版本和完整正文。版本冲突后须重新读取。

存档位于插件数据目录的 `role-state.sqlite3`。安装角色库、更新插件、停用角色均会保留数据，记录不会按时间自动清理。如需清空**所有角色**的存档，请先确认范围，停止插件并确认数据库已无连接，再移除数据库及其 SQLite 辅助文件。AstrBot 会话历史需独立管理。

**人设、读到的素材、存档摘要和工具结果都会进入模型请求。** 只放入允许模型处理的内容，切勿写入密钥。

## 按角色选择 AstrBot Skill

技能文件由 AstrBot 统一管理，每个技能只需一份 `data/skills/<技能名>/SKILL.md`。Qbot 可以为不同角色选择不同的技能清单。插件映射留空时沿用框架行为。AstrBot 4.30.5 的「无人设」和 `skills=null` 都会列出全部已启用的本地技能。

要让讲解员看到地图技能，其他角色看不到任何技能，可按以下步骤设置。

1. 在 AstrBot 管理面板维护共享技能库，创建两个未绑定的人设作为清单。`qbot-skills-empty` 明确不勾选任何技能（`skills=[]`），`qbot-skills-map` 只勾选地图技能。
2. 两份清单都将系统提示词、预设对话和自定义错误提示留空，工具选择保留 `tools=null`。4.30.5 创建接口要求非空提示词，可先创建，再通过 `PUT /api/v1/personas/{id}` 把 `system_prompt` 更新为空字符串。核实后再绑定，不要设为共享默认角色。
3. 在 Qbot 插件的「按角色选择 AstrBot Skill 清单」中每行填一条映射。等号右边为 AstrBot 人设 ID，多个角色可共用同一清单。

```text
*=qbot-skills-empty
museum=qbot-skills-map
```

启用映射必须有一条 `*=` 指向有效空清单。只保留第一行即可对所有角色关闭技能。Qbot 按本次实际角色选清单，撤权后重新选择。未匹配或专用清单失效时回到空清单。映射重复、空清单无效或无法取得独立消息配置时，Qbot 停止本次模型请求。

Qbot 只修改本条消息的配置快照。[AstrBot 原生注入](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.5/astrbot/core/astr_agent_runtime/main_agent/persona.py#L182-L283)的清单包含名称、简介和路径，不含正文。未启用计算机工具时，原生工具无法读取技能正文或执行脚本。通用文件工具可能读取整个技能库，清单无法隔离文件。请勿在共享库中放入密钥或需隔离的角色资料。

## 可选的公开导出

仅在希望随插件分发角色时执行本节。**导出会按名单重建仓库中的整个 `roles/` 和对应的打包清单条目。** 从名单移除的角色会从当前公开目录撤下，源文件、Git 历史和旧版本仍保留。

以下 `publish.toml` 同时保留公开助手并导出讲解员及地图。源目录须包含已审核的 `roles/assistant/` 和上文扩展后的 `roles/museum/`。即使角色卡已经声明素材，也要在公开名单中逐项选取。

```toml
[github]
roles = ["assistant", "museum"]

[github.resources]
museum = ["exhibits/map.md"]
```

在仓库根目录预览，先确认 `roles/` 和 `scripts/plugin-files.txt` 没有待处理的改动、未跟踪或被忽略的文件。

```sh
python3 scripts/publish_roles.py "$SOURCE"
```

核对名单和导出范围后写入工作区，再检查变更。

```sh
python3 scripts/publish_roles.py "$SOURCE" --apply
git status --short --untracked-files=all -- roles scripts/plugin-files.txt
git diff -- roles scripts/plugin-files.txt
```

[导出脚本](../scripts/publish_roles.py) 重建角色卡，保留标识、名称、模块顺序、功能与工具配置及选定素材。模型路由、TOML 注释、全局设置、访问规则和未选角色不会导出。**所有声明的提示词都会原样公开。** 脚本只识别部分常见凭据格式，务必逐份检查提示词、素材及 `git diff` 未显示的新增文件。脚本不会暂存、提交或推送。

[项目首页](../README.md) · [指令与权限](commands.md) · [QQ 消息](qq.md) · [开发与发布](development.md)
