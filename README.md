# Qbot

Qbot 是一个 AstrBot 插件，让 QQ 群聊和私聊各自使用合适的助手。你可以给不同会话分配角色，控制谁能切换模型、创建私聊任务，并把长回答自动排成适合手机阅读的图片。

自带 [Qbot 助手](roles/assistant/role.toml)。在仓库外[导入角色卡](docs/roles.md#导入-v3-角色卡)后，已接入 AstrBot 的 QQ 和 Telegram 可以使用同一份角色设定和[酒馆功能](docs/tavern.md)。两个平台各自保存剧情与记忆。聊天模型、消息接入和定时调度沿用 AstrBot。

## 常用指令

| 发送 | 可以看到 |
| --- | --- |
| `/帮助` | 当前身份在这个会话里能用的指令 |
| `/状态` | 当前角色、模型、思考等级和可用工具 |
| `/角色列表` | 当前会话有权使用的角色 |
| `/酒馆` | 使用预设、世界书、素材、剧情存档和记忆 |

私聊直接发送即可。需要提及机器人的群聊里，发送 `@机器人 /帮助`。以上指令共用[图片菜单](docs/commands.md#图片菜单与文字版)，适用于能发送 AstrBot 图片消息的适配器。要复制指令，可发送 `/帮助 文字` 或 `/酒馆 文字`。

## 安装

准备好 Linux、Python 3.12+ 和已接入聊天模型的 AstrBot。图片菜单需要本地 Playwright、Chromium 和中文字体。使用 QQ 长图和数学公式时，可按[长图安装说明](docs/qq.md#在-docker-中启用长图)一并准备依赖。

1. 在装有 Git 和 Bash 的机器上，从最近的发行标签构建插件包。

   ```sh
   git clone https://github.com/Qwake0908/Qbot.git
   cd Qbot
   tag=$(git describe --abbrev=0 --match 'v[0-9]*')
   bash scripts/package.sh "$tag"
   ```

2. 在 AstrBot 的插件管理页面上传脚本输出的 `dist/<标签>/astrbot_plugin_qbot.zip`，确认已启用且版本一致。
3. 在 AstrBot 指令管理中[停用内置插件的重复 `reset` 指令](docs/development.md#清空上下文)，保留 Qbot 的 `/reset` 和 `/clear`。
4. 发送 `/状态` 验证安装。若只使用 Qbot 的角色提示词，将 AstrBot 人格设为「无」，并检查当前会话是否另选了人格。

## 按需查阅

| 想做什么 | 从这里开始 |
| --- | --- |
| 管理用户、切换模型、设置思考等级 | [指令与权限](docs/commands.md) |
| 导入角色卡、创建 Markdown 角色、配置角色权限和工具 | [角色与会话](docs/roles.md) |
| 挂载资料、切换玩法、管理剧情与记忆、模拟注入 | [酒馆指南](docs/tavern.md) |
| 为世界书选择关键词、语义或混合匹配，配置向量提供商 | [世界书匹配](docs/tavern.md#世界书匹配) |
| 配置网页、知乎、搜图、统计和订阅生图 | [Magpie 工具](docs/magpie.md) |
| 配置长图、排查群聊定时消息 | [QQ 消息](docs/qq.md) |
| 理解代码、运行测试、打包与回滚 | [开发与发布](docs/development.md) |
| 在管理员私聊中使用 Codex 维护 Qbot | [可选的宿主机服务](deploy/README.md) |
