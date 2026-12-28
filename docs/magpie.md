# 用 Magpie 接入搜索、统计和图片

Qbot 可以单独使用。需要这些工具时，在 AstrBot 配置 Magpie 的 MCP 服务，并为聊天模型启用工具调用。用户用自然语言提问，发送 `/状态` 可以检查当前会话的工具。

| 需求 | 模型可选的工具 |
| --- | --- |
| 搜索网页、核对原文 | Magpie 的 `web_search` 和 `web_fetch` |
| 查知乎回答、全网搜索、看热榜 | 经 Magpie 路由的知乎官方 MCP |
| 找一张雷峰塔实景照片 | AnySearch 全网图片，模式为 `discover` |
| 找适合海报的极光素材 | AnySearch 图库，模式为 `asset`，使用前核对来源和许可 |
| 计算一组数的中位数 | Magpie 的 `run_code`，由模型传入本次计算需要的数据 |
| 按描述画图 | `generate_image`，排队时用原任务 ID 调用 `generation_result` |

## 配置服务

以下约定适用于 AstrBot 4.30.5 和 Magpie 0.1.7867。上游账号和订阅由管理员在 Magpie 中管理。Qbot 无需保存提供商密钥，也无需启用终端、浏览器控制或额外安装 Skill。

1. 在 Magpie 配置网页搜索的来源和回退顺序。启用需要的订阅生图模型。给 Qbot 单独签发一把网关密钥，只授予下表列出的 MCP 工具和选定的图片模型。使用订阅时可限定为 `codex/gpt-image-2`。
2. 在 Magpie Library 启用 MCP 路由。将知乎官方服务注册为 `qbot_zhihu`，将 [AnySearch 官方 MCP](https://www.anysearch.com/docs/mcp-install) 注册为 `qbot_images`。两项均采用本机配置，分发目标为空。把授权头留在 Magpie，禁用未使用的工具，包括知乎直答。
3. 在 AstrBot 添加下表中的服务。传输方式为 `streamable_http`，URL 使用容器可达的 Magpie 根地址加表中路径，不带 `/v1`。通过 `Authorization` 请求头传递专用 Bearer 密钥。若经过代理，只放行所需路径与 GET、POST，保留认证和 MCP 会话、协议版本、事件流相关请求头，关闭响应缓冲。
4. 核对工具列表，分别验证网页、图片和知乎查询。已有直连时，先验证路由结果，再停用对应直连。检查角色的 `tools.enable` 和 `tools.disable`，保留需要的 `send_message_to_user` 权限。

| AstrBot 服务名 | 路径 | 网关密钥允许的工具 |
| --- | --- | --- |
| `magpie_web` | `/mcp/magpie/web-search` | `magpie-web-search/web_search`、`magpie-web-search/web_fetch` |
| `magpie_image` | `/mcp/magpie/image` | `magpie-image/generate_image`、`magpie-image/generation_result` |
| `magpie_hub` | `/mcp/magpie/hub` | `qbot_zhihu/zhihu_search`、`qbot_zhihu/global_search`、`qbot_zhihu/hot_list`、`qbot_images/search` |

上表的服务名用于确定 AstrBot 工具名。例如图片搜索为 `mcp__magpie_hub__qbot_images__search`，统计为 `mcp__magpie_hub__run_code`。角色规则中的 `mcp__zhihu__hot_list` 和 `mcp__magpie_hub__qbot_zhihu__hot_list` 等价，站内和全网搜索也适用，禁用优先。模型提供商自带的联网能力由上游管理。

## 使用边界

- Magpie 的代码模式向路由入口提供 `run_code`。它运行隔离的 JavaScript，能调用这把密钥在路由中可见的工具，不能直接读取聊天库、文件或终端。只传计算所需的数据。群历史取样做统计时注明范围，重复页不重复计数。禁用四个路由工具中的任一个时，Qbot 同时隐藏统计入口，调用前再核对原生权限。也可以单独关闭统计。若要扩大网关密钥的工具范围，先重新核对代码模式能调用的工具。
- [AnySearch 的图片能力](https://api.anysearch.com/v1/sub-domains?domain=resource)使用 `resource.image`。单次返回 1 至 4 张已核验的图片，实际数量可能更少。Qbot 只从结果中的公网 HTTPS 地址取图，检查大小、像素与解码结果，按文件内容去重并保留实际尺寸及来源信息。Pexels 照片优先使用等比例的移动端版本。图片搜索会消耗现有搜索额度。
- 发图片时，每张图使用一个 `image` 组件，可在同一个 `messages` 数组里附上简短说明。Qbot 会把命中的直链换成本轮事件的临时文件，交给 AstrBot 鉴权和发送。生图返回的图片块交给 AstrBot 缓存，取到任务 ID 时继续查询同一个任务。文章插图见 [QQ 消息](qq.md#正文配图)。

升级后复核 [MCP 路由及代码模式](https://github.com/yetone/magpie/blob/v0.1.7867/docs/subsystems/mcp-router.md)、[网页搜索](https://github.com/yetone/magpie/blob/v0.1.7867/internal/gateway/search_mcp.go)、[生图与结果查询](https://github.com/yetone/magpie/blob/v0.1.7867/internal/gateway/image_mcp.go)和图片结果格式。可用 [工具测试](../tests/test_magpie.py) 检查权限、筛选和附件缓存。
