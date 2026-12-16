# Qbot 宿主机开发服务

此功能可选。只安装 AstrBot 插件时无需安装 Codex。开发服务面向单台受信任的 Linux 开发机，宿主机需要 systemd 255、Python 3.12、Git、可在隔离环境执行命令的本地 Codex CLI，以及支持 Responses 和流式输出的本地模型网关。AstrBot 容器需要与宿主机共享 Qbot 插件数据目录。

## 边界

- 插件验证管理员身份。宿主机通过本地套接字权限和对端 UID 识别 AstrBot。可以该 UID 执行任意代码的其他进程及 AstrBot 插件均处于同一信任边界。只安装可信插件，勿向其他容器或网络暴露套接字。
- 代理进程只读取指定 main 提交中的项目文本，过滤未跟踪文件、隐藏文件、链接、常见密钥和本机配置。单个文件至多 256 KiB，总量至多 3 MiB，至多 512 个文件。凭据检查只能识别常见格式。提交过的公开源码和开发需求会交给所选模型。请先确认该模型可处理这些内容。
- 每次任务使用临时账号、独立根目录、私有网络和临时文件系统。在临时环境里运行 Codex 的 workspace-write 沙箱，不挂载原仓库、Docker 套接字、用户主目录、角色库或线上数据库。开发环境不含 QQ 适配器，适合运行标准库测试。完整联调仍在发布前执行。
- 模型请求经临时口令和本地套接字转发。代理进程只允许固定模型的 Responses 路径，用独立网关密钥替换口令。仅接受本机回环地址上的 HTTP 网关。模型运行目录里没有网关密钥。
- 宿主机检查文件路径、类型、大小及源码基线，自行生成补丁。开发服务、权限入口及开发约束等文件禁止从聊天修改。模型的报告不能证明测试已经通过。应用前可在宿主机只读查询 jobs.sqlite3 中对应编号的 patch 字段核对完整差异。应用后用 `git diff` 复核并独立测试，服务不会运行改动后的宿主机代码。

## 安装与核验

1. 选取已审核的发行标签。将其中 `scripts/codex_*.py` 四个文件安装到 `/opt/qbot-codex/scripts/`，目录及代码由 root 持有，不能由仓库、插件或工作进程改写。不要从可编辑的仓库直接启动系统服务。
2. 在 `/etc/qbot-codex/gateway` 放置仅允许开发模型、禁用 MCP 的独立网关密钥。目录权限 0700，文件权限 0600，均由 root 持有。勿把密钥写入服务模板、日志或命令参数。
3. 准备空的隔离根目录。以下命令只适用于首次安装且系统使用合并的 usr 目录布局。只在核对路径后执行。

```bash
root=/opt/qbot-codex/root
sudo install -d -m 0755 "$root"/{usr,etc,proc,dev,sys,tmp,work,run,opt,gateway}
for name in lib lib64 bin sbin; do sudo ln -s "usr/$name" "$root/$name"; done
printf '127.0.0.1 localhost\n' | sudo install -m 0644 /dev/stdin "$root/etc/hosts"
```

4. 在仓库外生成三个同名去掉 `.in` 后缀的 systemd 单元。替换下表全部占位符，使用无空格的绝对路径和受信任的值。

| 占位符 | 值 |
| --- | --- |
| `@USER@` | 拥有 Qbot 正式仓库并与 AstrBot 同 UID 的宿主机用户 |
| `@REPO@` | 仅指向正式 Qbot 仓库，不通过链接 |
| `@DATA@` | 已初始化的 Qbot 插件数据目录，建议 0700 |
| `@CLI@` | Codex 发行版所在的真实目录，包含 bin/codex 和 codex-resources/bwrap |
| `@MODEL@` | 网关公布的完整开发模型 ID |
| `@PORT@` | 本地网关端口 |

5. 核实该 CLI 的 bwrap 已受系统支持。AppArmor 使用实际路径匹配，升级 CLI 后要核对路径和配置。不要关闭全局安全机制。用 `systemd-analyze verify` 检查单元，把核对过的单元放在 `/etc/systemd/system` 下，然后运行以下命令。

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now qbot-codex.service
systemctl is-active qbot-codex.service qbot-codex-worker.socket
```

6. 确认插件数据目录的 `codex.sock` 属于指定 UID，权限为 0600。用 QQ 管理员私聊发送 `/codex 帮助`，然后让它只读报告插件版本号。验证完成后才发送开发需求。可在测试仓库验证应用和冲突处理。

## 更新、撤销和清理

先停止接收新任务并等待在途任务结束，确认无需保留的补丁可用取消指令移除。更新时安装目标标签中的脚本和对应单元，重载 systemd 并重新启动开发服务。回退时使用上一份兼容的已审核标签。卸载时禁用并停止 qbot-codex.service 和 qbot-codex-worker.socket，撤销专用网关密钥，移除对应单元并重载 systemd。任务记录位于 `/var/lib/qbot-codex/jobs.sqlite3`，七天后自动清理。需要立即清空时，先确认影响范围并停止服务，单独处理该数据库。无需更改 AstrBot 的聊天模型或重启容器。
