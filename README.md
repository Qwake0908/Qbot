# Qbot

Qbot 是面向群聊上下文问答的 Python 助手项目。当前提供开发规范和 Python 环境检查。

## Codex Cloud

选择仓库 `Qwake0908/Qbot` 和分支 `main`，在 Install script 中填写以下命令，Start skill 留空。

```bash
bash scripts/setup.sh
```

## 本地开发

在 Linux 仓库根目录执行同一条命令。脚本使用 Python 3.12 或更高版本创建或复用 `.venv`，并通过内存数据库检查 SQLite。检查只依赖 Python 标准库。

后续命令可直接使用 `.venv/bin/python`。开发约定见 [AGENTS.md](AGENTS.md)。
