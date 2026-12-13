# Linux 后台机器人（0.5.1）

面向 Ubuntu / Debian、x64、systemd，沿用 Windows 机器人的中台协议。中台负责理解任务、签发授权、接收结果和审批；机器人负责本机执行、调度、监控、去重、断线恢复和结果上报。

## 已实现的能力

| 能力 | Linux 实现 |
|---|---|
| 开机自启、异常退出恢复 | systemd 服务，后台运行 |
| 聊天命令 | `command.run` 使用 Bash，无交互输入，默认 30 秒、最多 45 秒 |
| CPU 与进程 | `/proc/stat` CPU 增量采样、进程查询 |
| 服务 | systemd 服务查询、启动、停止、重启 |
| 文件与日志 | UTF-8 读写、SHA256 修改前校验、目录清单、日志末尾 |
| 持续监控和修复 | 共享 Trigger 调度、任务租约、有限修复、异常及结果上报 |
| 邮件 | 机器人上报异常，中台按现有 SMTP 配置发送 |
| 整机重启 | 独立签名流程，中台确认强制关闭应用后只执行一次；用内核 boot ID 与 btime 核验恢复 |
| 仅一次自动登录桌面 | Linux 不支持 Windows 的此项功能，能力中明确上报不支持 |

Linux 路径按大小写区分。文件操作逐层使用 `openat` 与 `O_NOFOLLOW`，通过文件描述符核验实际路径；机器人身份、配置和状态由 root 权限保护。Bash 命令由获得中台授权的机器人服务执行，服务管理和整机重启需要 root；模型生成的内容仍需经过中台与机器人两层校验。

## 安装前准备

安装包包含 .NET 10 运行时，无需另装 .NET SDK。目标机需要 Python 3、Bash、systemd，以及运行时依赖的 glibc、OpenSSL、ICU、zlib 等系统库。安装脚本使用 `ldd` 检查依赖，不会自动安装软件。Ubuntu 22.04 / 24.04 与 Debian 12 / 13 是建议的实机验收环境；发行版支持与系统库须以目标机实际配置为准。

先在中台“机器人”页生成注册密钥。目标 Linux 电脑需要能访问中台 HTTPS 地址，不能把另一台电脑的 `127.0.0.1` 当作中台地址。仅在中台和机器人位于同一台机器时可显式允许回环 HTTP。

## 首次安装

```bash
tar -xzf Robot-0.5.1-linux-x64.tar.gz
cd Robot-0.5.1-linux-x64
sudo install -m 600 /dev/null /root/robot-enrollment.txt
sudo nano /root/robot-enrollment.txt
# 在文件中填写中台刚生成的注册密钥，不要将密钥放进命令行参数。
sudo bash install.sh --instance office01 \
  --central-url https://your-central-host \
  --enrollment-token-file /root/robot-enrollment.txt \
  --name linux-office01
sudo systemctl status multiagent-robot-office01.service
sudo journalctl -u multiagent-robot-office01.service -n 50 --no-pager
```

首次登记成功后，机器人会从自己的配置中清除注册密钥；用于安装的 `/root/robot-enrollment.txt` 可以手动删除。中台应出现机器人名称、Linux 能力、0.5.1 版本和持续更新的心跳。安装脚本报告 systemd 启动成功，不等同于中台连接成功。

程序位于 `/opt/multiagent-robot/office01`，配置位于 `/etc/multiagent-robot/office01/robot.json`，身份、SQLite 状态、日志和默认工作区位于 `/var/lib/multiagent-robot/office01`。机器人命令无本地弹窗、无本地审批等待。

## 更新及卸载

解压新版本后执行：

```bash
sudo bash install.sh --instance office01 --update
```

更新保留配置、机器人身份及任务状态，先停止原服务，切换版本目录并启动；启动失败会切回已有版本。相同版本不覆盖重装。卸载服务并保留状态：

```bash
sudo bash uninstall.sh office01
```

## 验收边界

本次在 Windows 上完成 Linux x64 交叉发布、协议和可移植单元测试，以及安装包逐文件校验。此电脑没有 Ubuntu / Debian 实例，尚未验证 Linux 原生系统调用、systemd 实际启动或真实整机重启。Linux 原生文件与 Bash 测试在 `robot-linux/tests` 中，需在目标 Linux 环境执行；开发测试不会实际重启电脑。

实机验收顺序：安装并确认心跳 → 查询 CPU → 在默认工作区读写测试文件 → 创建持续监控 → 测试服务查询与指定服务管理 → 确认异常及恢复上报 → 最后在允许重启的测试机保存工作后验收单次重启。不要将编译通过作为真实重启成功的证据。
