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

[`/生图模型`](commands.md#生图模型) 读取当前会话中 `generate_image` 的 `model.enum`。修改 Magpie 授权后，重新连接 AstrBot 中的 `magpie_image` 以刷新清单。未提供枚举、角色禁用了该工具或调用者无权使用时，菜单不列出模型。

会话偏好只作用于新建的生图请求。用户临时指定其他模型时，聊天模型可以传入本次的 `model`。省略参数时，Qbot 补入已保存且仍在清单内的模型 ID。没有偏好或原选项已下线时，交由 Magpie 选择默认值。查询已有任务始终沿用原任务 ID。

## 聊天模型的图片与线路

Qbot 在请求进入网关前[限制历史图片](commands.md#聊天图片与错误提示)。多轮工具调用还可使用 Magpie 的模型级限制。例如 `magpie provider set codex max-images.gpt-6.3-astra=4` 对该实例中使用这个订阅模型的所有客户端生效。它不限制生图数量，也不能替代网关的请求体大小限制。

使用 Mihomo 时，可为 `chatgpt.com` 及子域设置独立的 `fallback` 组，把域名规则放在通用规则前。每 60 秒检查一次 `https://chatgpt.com/backend-api/codex/models`，超时 5 秒。此路径的无凭据探测预期返回 401 或 405。切换节点只影响后续连接，已断开的请求仍可能失败。使用同一代理的其他 ChatGPT 客户端也会遵循该规则，OpenAI API 可保留原线路。

## 公网访问回退

在 AstrBot 的 Qbot 插件配置中，把 `web_fallback_proxy` 设为受信任的 `socks5://IP:端口` 并重载插件。留空关闭。需要 AstrBot 自带的 `httpx[socks]`。代理地址由运维人员配置，消息和模型参数不能选择出口。

| 请求 | 先用 | 失败后 |
| --- | --- | --- |
| 网页正文 | Magpie 的 `web_fetch` | 仅对明确的网络故障，经专用出口获取最多 5 MiB 的静态文本或 HTML，保留来源、标题和分页位置 |
| 搜图候选、长图配图 | Qbot 直连图片站 | 通过专用出口再下载一次，使用同样的图片校验 |
| QQ、Telegram 的远程附件 | 优先复用本轮缓存，未命中时直连 | 经专用出口取回文件，交给 AstrBot 鉴权和投递 |

- 只对公网 HTTP、HTTPS 默认端口的读取请求回退。超时、连接中断、解析故障和 502、503、504 可触发回退。网站拒绝、限流、工具权限不足、内网目标和超限文件直接结束。每次跳转重新检查目标地址，最多跟随 3 次，禁止 HTTPS 降级。TLS 校验始终开启。搜图和正文配图只接受 HTTPS。
- Qbot 直连与代理连接都固定到校验过的公网 IP，保留原站域名进行 TLS 验证。进入备用线路后，即使本地解析成功，也会通过 [Google 公共 DNS](https://developers.google.com/speed/public-dns/docs/doh/json) 独立查询目标主机名，重新检查解析结果。同一实例并发下载同一域名时可复用查询，缓存最多 128 项，按 DNS 有效期保留至多 60 秒。备用解析网络故障时可使用已校验的本地公网地址。下载不附加聊天内容、Cookie、模型或平台密钥。原站及代理仍能看到网络请求涉及的地址。
- `send_message_to_user` 每次最多预取 8 个远程附件，最多同时下载 4 个，含排队限时 60 秒。每张图片上限 5 MiB，语音、视频和其他文件每个上限 20 MiB。最终仍受平台限制。部分失败时保留其余附件并向模型报告缺失项，全部失败时不单独发送说明。消息投递不会因下载回退而重试。临时文件由 AstrBot 在事件结束时清理。
- 此设置只影响 Qbot 处理的公网内容。搜索服务内部请求、模型供应商自带工具、平台 API、其他插件和共享代理的默认规则保持各自配置。

使用 Mihomo 时，可增加独立的 SOCKS 入站并绑定容器网关，禁用 UDP。用入站专属子规则限制来源为 AstrBot 容器地址，拒绝非公网和非 80、443 端口，只把已校验的目标 IP 交给专用节点组，最后拒绝其他流量。用独立的节点健康检查选择可用线路，探测地址应能稳定返回预期状态码。容器网络变化后复核来源地址和网关。先验证配置，再热加载。验收时分别测试容器取图、网页分页、其他来源被拒和原有客户端正常访问。移除出口前先清空插件设置并重载 Qbot。

## 使用边界

- Magpie 的代码模式向路由入口提供 `run_code`。它运行隔离的 JavaScript，能调用这把密钥在路由中可见的工具，不能直接读取聊天库、文件或终端。只传计算所需的数据。群历史取样做统计时注明范围，重复页不重复计数。禁用四个路由工具中的任一个时，Qbot 同时隐藏统计入口，调用前再核对原生权限。也可以单独关闭统计。若要扩大网关密钥的工具范围，先重新核对代码模式能调用的工具。
- [AnySearch 的图片能力](https://api.anysearch.com/v1/sub-domains?domain=resource)使用 `resource.image`。单次返回 1 至 4 张已核验的图片，实际数量可能更少。Qbot 只从结果中的公网 HTTPS 地址取图，检查大小、像素与解码结果，按文件内容去重并保留实际尺寸及来源信息。Pexels 照片优先使用等比例的移动端版本。图片搜索会消耗现有搜索额度。
- 发图片时，每张图使用一个 `image` 组件，可在同一个 `messages` 数组里附上简短说明。Qbot 会把命中的直链换成本轮事件的临时文件，交给 AstrBot 鉴权和发送。生图返回的图片块交给 AstrBot 缓存，取到任务 ID 时继续查询同一个任务。文章插图见 [QQ 消息](qq.md#正文配图)。

升级后复核 [MCP 路由及代码模式](https://github.com/yetone/magpie/blob/v0.1.7867/docs/subsystems/mcp-router.md)、[网页搜索](https://github.com/yetone/magpie/blob/v0.1.7867/internal/gateway/search_mcp.go)、[生图与结果查询](https://github.com/yetone/magpie/blob/v0.1.7867/internal/gateway/image_mcp.go)和图片结果格式。可用 [工具测试](../tests/test_magpie.py) 检查权限、筛选和附件缓存。
