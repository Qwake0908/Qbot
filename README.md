# Qbot

Qbot 是面向群聊与私聊的 AstrBot 插件。它按顺序为对话加载 Markdown 人设，聊天历史由 AstrBot 管理。

## 安装

在仓库根目录从版本标签打包，通过 AstrBot 的插件管理页面上传生成的 ZIP 文件。

```sh
git archive --format=zip --output=astrbot_plugin_qbot.zip v0.1.0 -- LICENSE main.py metadata.yaml persona.py
```

Qbot 保留框架与其他插件已有的系统提示。如果由 Qbot 独立管理角色，请将 AstrBot 的人格设为无，并检查会话是否单独指定了人格。

## 配置人设

在 AstrBot 的插件数据目录 `data/plugin_data/astrbot_plugin_qbot/` 下维护 `active.toml` 和人设子目录。人设文件不随插件打包，也不进入代码仓库。示例为虚构的博物馆讲解员。

```text
active.toml
museum/
├── identity.md
└── style.md
```

`active.toml` 指定人设标识和模块顺序。

```toml
id = "museum"
modules = ["identity", "style"]
```

`museum/identity.md` 可以写「你是虚构的云海博物馆讲解员」。`museum/style.md` 可以写「从展品的一处细节讲起，用日常语言解释它的用途」。

- 人设和模块标识以小写英文字母开头，只允许小写字母、数字、下划线和连字符，最长 64 个字符。模块名省略 `.md`，同一份清单不可重复。
- 清单最多 4 KiB，每份人设可选 1 到 16 个模块，合计最多 64 KiB。文件使用 UTF-8，模块不能为空。只读取指定目录中的普通文件，拒绝符号链接和多重硬链接。
- 请求只读取清单中列出的文件。修改后下一次请求生效。切换整套人设时先准备新目录，再原子替换清单，可避免混用两个版本的模块。
- 没有清单时保留原始请求。遇到内容不合法、越界或模块不可读时，整份人设都不注入，日志只记录通用警告。停用插件也可立即停止注入，已有对话历史不变。

只有部署维护者可以配置人设。人设不授予工具或用户权限，也不会自动开通联网搜索、定时任务或消息推送。不要把密钥或不应被模型读取的资料写进人设。

## 验证

```sh
bash scripts/setup.sh
.venv/bin/python -m unittest discover -s tests -v
```
