# QQ 消息

适用于 AstrBot 的 QQ 官方 WebSocket 和 Webhook 适配器。默认助手开启长图，其他新角色默认关闭。在[角色卡](roles.md)的 `[features]` 中设置 `qq_reply_policy = true` 即可开启。关闭时沿用 AstrBot 的流式和推理展示设置，Qbot 不提示限长，也不将该角色的消息转图。

## 等待与超时

QQ 群聊或私聊使用非流式回复时，模型开始处理 180 秒后仍未结束，Qbot 会提示一次。重试和工具调用不会重复提示。正常结束、取消或插件卸载时会清理计时器。定时任务、主动消息和流式回复不发等待提示。最终因模型请求超时失败时，Qbot 将原始报错换成简短的重试建议。

等待提示不改变请求时限。部署时可把 AstrBot 的 Magpie 来源 `timeout` 设为 300 秒，配套代理 `proxy_read_timeout` 设为 330 秒。AstrBot 4.30.5 的 `agent.config.model.request_max_retries` 设为 2 表示包含首轮在内最多尝试两次。重试或多轮工具调用会延长总耗时。

## 长回答如何显示

在 AstrBot 的 Qbot 插件配置中选择「QQ 长图样式」。默认书卷（`paper`）使用暖色纸面和宋体，也可选青玉（`jade`）或夜航（`night`）。同一选择用于所有已开启长图的角色。

| 内容 | 发送形式 |
| --- | --- |
| 普通问答 | 尽量控制在 100 字以内。含前缀不超过 200 字时直接发送文字 |
| 超过 200 字的回答 | 本地渲染为 PNG |
| 数学公式 | 行内 `$...$`、`\(...\)` 和独立公式 `$$...$$`、`\[...\]` 均会触发转图，代码中的公式示例除外 |
| 结构化的多条新闻简报 | 即使不足 200 字也可转图，短的单条消息仍可发文字 |
| 个别公式无法排版 | 在原位置显示 TeX 源文，其余内容正常排版 |
| 超出图片容量 | 末页标注节选 |
| 渲染失败 | 短回复保留原文，超长回复发标注了节选的短文字 |

Qbot 等完整回复生成后再判断发送方式，关闭本轮流式发送和推理展示。普通回复合并统计所有文字片段，标点、空格、换行、Markdown 标记和 AstrBot 回复前缀都计入。定时任务等主动消息在调用 `send_message_to_user` 前处理，鉴权和发送仍由 AstrBot 完成。其他插件直接发给平台的消息不经过此流程。

### 排版和依赖

使用 Markdown 写正文。一级标题后可用引用段作摘要，二级标题划分章节。支持列表、表格和带语言名的代码围栏。新闻每条一节，正文后附来源。链接显示名称和域名，图片只显示说明文字。

- Markdown-it 禁用原始 HTML，Pygments 高亮常用语言，KaTeX 使用本地字体。浏览器禁用网络，不会请求消息中的网址或将正文发送给外部渲染服务。
- 图片宽 1000 像素，单张最高 7680 像素。书卷采用中度紧凑排版，正文 40 像素，行高 1.47 倍，两侧各留 48 像素。青玉和夜航的正文均为 42 像素。长文自动分页，最多 4 张，输入上限 16,000 个字符。单条消息最多排版 128 个公式，每个不超过 2,048 个字符。过宽公式先缩放，仍放不下时改为可换行源码。
- Chromium 按需启动，每次渲染使用独立上下文，最多同时处理两条消息。插件卸载时关闭浏览器。频道和主动消息的临时图片交给 AstrBot 清理。

### 在 Docker 中启用长图

AstrBot 4.30.5 官方镜像已有 markdown-it-py、Pygments 和 Noto CJK 字体。使用[长图镜像定义](../deploy/renderer.Dockerfile)补充 Playwright、Chromium 和 KaTeX。在仓库根目录执行以下命令，构建上下文仅包含部署目录。

```sh
docker build -f deploy/renderer.Dockerfile \
  --build-arg ASTRBOT_IMAGE=docker.io/soulter/astrbot:v4.30.5 \
  -t qbot-astrbot:4.30.5-render1 deploy
```

在 Compose 中将 AstrBot 的 `image` 改为上述本地标签，保留原有用户和数据挂载，使用 `docker compose up -d --no-deps --pull never astrbot` 更新。升级 AstrBot 时按新基础镜像重新构建并验证。日常更新 Qbot 只需替换插件包。若要回滚，恢复配套的旧版插件和原镜像引用，再重建 AstrBot 容器。

自行准备环境时，按镜像定义安装 [Playwright](https://playwright.dev/python/docs/browsers) 对应的 Chromium Headless Shell 和系统库，将 [KaTeX](https://katex.org/docs/browser) 发行包的 `dist` 目录设为 `QBOT_KATEX_DIR`。保留其许可证、`katex.min.js`、`katex.min.css` 及 `fonts/*.woff2`。运行账户需要能够读取上述文件、执行浏览器并写入临时目录。

## 重启后如何恢复群聊投递

AstrBot 4.30.5 的 QQ 适配器用同一种消息类型表示群和频道，具体场景保存在内存中。重启后，适配器可能在收到第一条新消息前跳过主动群发。Qbot 会记住已确认的群聊场景，启动时交还给适配器。

1. 确认已持久化 AstrBot 数据目录，并由群主在 QQ 授予主动发言权限。
2. 安装插件后，在目标群发一条能到达机器人的消息。只接收提及时，@ 机器人一次即可。
3. 插件初始化、热重载或平台加载时会自动恢复场景。更换平台实例 ID 或机器人后，需要重新完成第 2 步。

Qbot 核对适配器、连接及原始事件中的 `group_openid`，只记录它与当前群标识一致的事件。私聊、频道、消息正文和历史会话列表不能用于推断群号。插件键 `qq_group_scenes_v1` 仅保存平台实例 ID、机器人 AppID 和群 OpenID，重复收到同一群的消息不会重复写入。

### 退群与停用

两种适配器都没有向插件转发退群事件。退群后请先停用该群的定时任务，再在插件配置「清理并排除的 QQ 群场景」中添加 `平台实例ID:机器人AppID:群OpenID`，例如 `demo:10001:exampleGroup`。群 OpenID 取该群会话标识的末段，不能填 QQ 群号。

保存并重载插件会移除匹配的持久记录，并跳过该群后续的记录。移除排除项后需重新接收群消息。停用插件会停止记录和恢复，已有数据保留。两种操作都不会清空适配器的运行缓存或撤销腾讯权限。

### 投递失败时

先确认任务本身已创建且启用、角色可用 `send_message_to_user`，再核对 QQ 主动发言权限。场景恢复不会创建任务或补发错过的消息。

升级 AstrBot 后若恢复失败，请查看插件警告，并核实适配器仍提供 [remember_session_scene](https://github.com/AstrBotDevs/AstrBot/blob/v4.30.5/astrbot/core/platform/sources/qqofficial/qqofficial_platform_adapter.py#L640-L648)。新群消息也可让适配器自行识别场景。

要验证重启后的投递，在允许主动发言的测试群完成一次记录。在获准重启的测试环境中重启 AstrBot，保持群内安静，等 QQ 连接就绪后用原生未来任务发送测试消息，以手机 QQ 的接收结果为准。

[项目首页](../README.md) · [指令与权限](commands.md) · [角色与会话](roles.md)
