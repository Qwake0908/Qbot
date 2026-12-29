# Qbot

Qbot 是一个 AstrBot 插件，让 QQ 群聊和私聊各自使用合适的助手。你可以给不同会话分配角色，控制谁能切换模型、创建私聊任务，并把长回答自动排成适合手机阅读的图片。

自带 [Qbot 助手](roles/assistant/role.toml)。在仓库外[导入一份 V3 JSON 角色卡](docs/roles.md#导入-v3-角色卡)，已接入 AstrBot 的 QQ 和 Telegram 就能按权限选择角色、开场和卡内世界书。两个平台的对话历史各自保存。聊天模型、消息接入和定时调度沿用 AstrBot。

## 先试这三条指令

| 发送 | 可以看到 |
| --- | --- |
| `/帮助` | 当前身份在这个会话里能用的指令 |
| `/状态` | 当前角色、模型、思考等级和可用工具 |
| `/角色列表` | 当前会话有权使用的角色 |

私聊直接发送即可。需要提及机器人的群聊里，发送 `@机器人 /帮助`。

## 安装

准备好 Linux、Python 3.12+ 和已接入聊天模型的 AstrBot。使用 QQ 长图和数学公式时，先按[长图安装说明](docs/qq.md#在-docker-中启用长图)准备浏览器和字体。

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
| 导入 V3 角色卡、创建 Markdown 角色、配置素材与存档 | [角色与会话](docs/roles.md) |
| 配置网页、知乎、搜图、统计和订阅生图 | [Magpie 工具](docs/magpie.md) |
| 配置长图、排查群聊定时消息 | [QQ 消息](docs/qq.md) |
| 理解代码、运行测试、打包与回滚 | [开发与发布](docs/development.md) |
| 在管理员私聊中使用 Codex 维护 Qbot | [可选的宿主机服务](deploy/README.md) |
