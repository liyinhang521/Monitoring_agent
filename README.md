# 内网多 Agent 协作平台（Monitoring Agent）

面向内网 Windows 终端的多 Agent 监控与运维中台。管理员在浏览器里用自然语言下达目标，中台把任务分配给目标机器上的机器人进程，由机器人调用受限的工具完成采集、诊断和处置，并把结果、证据与异常回传中台。

- 中台：Python 3.12 + FastAPI + SQLite，托管前端静态资源，负责账号、机器人登记、任务、对话、警告、批复与审计。
- 机器人：.NET 10 自包含 Windows 服务（另有 Ubuntu/Debian x64 systemd 版本），以 `LocalSystem` 运行，主动心跳拉取指令，不开放入站端口。
- 前端：React + Vite + TypeScript 单页控制台。

当前版本 **0.5.1**。

## 主要能力

| 能力 | 说明 |
| :--- | :--- |
| 对话式运维 | 聊天中输入 `@机器名` 或 `@all` 下发目标，机器人自主选择工具并回答 |
| 受控工具集 | CPU 采样、进程清单（含所在会话号）、服务状态、文件清单、日志尾部、文本读写、非交互 PowerShell、服务启停、桌面启动 |
| 桌面会话启动 | `desktop.launch` 把 GUI 程序创建到登录用户的交互桌面（`winsta0\default`），避免服务会话下“启动成功但用户看不到窗口” |
| 持续监控 | 由聊天生成监控任务与 Trigger，支持暂停、继续、停止、删除，异常恢复后警告自动归档 |
| 警告与批复 | 异常、修正进展、恢复证据集中展示；已确认或已恢复的警告可删除；需人工决策的事项进入批复 |
| 单次重启与自动登录 | 明确授权的整机重启，可选“仅下一次”自动登录并验证目标桌面 |
| 安全边界 | 设备凭证、请求签名、参数白名单、路径校验、CSRF/HTTPS/限流、租约到期、全量审计 |

## 架构

```
浏览器 (React SPA)
   │  HTTPS（企业反代或内网隧道）
   ▼
中台 FastAPI ── SQLite（data/platform.db）
   │  签名快照 / 心跳 / 指令回执
   ▼
机器人服务（LocalSystem，Session 0）
   ├─ 工具执行：文件 / 进程 / 服务 / 命令 / 桌面启动
   ├─ 持续监控 Trigger 与修正
   └─ 桌面会话：通过用户令牌启动 GUI 程序到 Session 1
```

- 中台只做“提议—授权—审计”，机器人只执行被授权的步骤；两者通过带签名与租约的协议通信。
- 服务运行在 Session 0，因此 GUI 程序必须用 `desktop.launch` 启动，`command.run` 里的窗口用户看不到。
- 中台默认只监听 `127.0.0.1`，生产环境由批准的 HTTPS 反向代理终止 TLS（见 `config/nginx-platform.conf`）。

## 目录结构

```
backend/platform_api/   中台服务：鉴权、机器人、任务、对话、警告、批复、协议
backend/tests/          中台自动化测试（pytest）
frontend/src/           控制台源码（React + TS），构建产物 dist 由中台托管
robot/                  Windows 机器人源码与测试（.NET 10）
robot-linux/            Linux（systemd）机器人源码
scripts/                构建、安装、启动、验证脚本
config/                 反向代理与模型主机白名单示例
docs/                   架构、协议、安装、验收等说明文档
```

运行期数据（`data/`）、构建产物（`bin/`、`obj/`、`frontend/dist/`）、发布包（`releases/`、`artifacts/`）与临时目录（`work/`、`outputs/`）不纳入版本控制，详见 `.gitignore`。

## 快速开始（开发环境）

依赖：Windows x64、Python 3.12、Node.js 18+、.NET 10 SDK。

```powershell
# 1. 准备 Python 虚拟环境与前端依赖
& .\scripts\Prepare-Development.ps1

# 2. 启动中台（默认 http://127.0.0.1:8765）
& .\scripts\Start-Platform.ps1 -OpenBrowser
```

也可手动启动：

```powershell
& .\.venv\Scripts\python.exe .\scripts\run_server.py --dev --port 8765
```

`--dev` 仅用于本机开发：允许 loopback 上的 HTTP 访问，并放宽会话 Cookie 的 `Secure` 标记。首次访问会引导创建管理员账号，之后在“机器人 → 密钥配置”生成一次性注册密钥。

## 安装机器人

开发包：`releases/Robot-0.5.1-win-x64.zip`（自包含 `ManagedRobot.exe`、安装/卸载脚本与逐文件清单）。

```powershell
# 重新生成开发包（开发包未做企业代码签名）
& .\scripts\Build-RobotPackage.ps1 -Version '0.5.1' -AllowUnsignedDevelopment

# 本机更新（保留身份、配置与任务状态）
.\Update-Robot-ThisComputer.cmd
```

安装器配置 `LocalSystem` 身份、开机自启与崩溃恢复；机器人无托盘、无本地审批界面。详细步骤与 Linux 版本见 `docs/robot-installation.md`、`docs/linux-robot.md`。

## 使用流程

1. 设置页保存模型连接与中台指令，并测试连接。
2. 机器人页生成一次性注册密钥，在目标电脑完成登记；接入后用 `@机器名` 直接对话。
3. 提出目标，机器人自主选择工具、执行并回答。
4. 需要持续处理时在对话里说明周期和目标，机器人生成监控任务与 Trigger。
5. 任务页查看进度与最近结果，支持暂停、继续、停止、删除。
6. 警告页查看异常、修正进展与恢复证据；批复页处理需人工决策的事项。
7. 已撤销的机器人可在详情页“恢复绑定”（沿用原设备凭证，任务与 Trigger 不自动恢复）。

## 测试

```powershell
& .\.venv\Scripts\python.exe -m pytest backend\tests -q
& 'C:\Program Files\dotnet\dotnet.exe' test robot\tests\Robot.Tests.csproj
Push-Location frontend; npm.cmd test; npm.cmd run build; Pop-Location
```

机器人联调脚本使用隔离数据和只读工具，不安装服务、不授权重启：

```powershell
& .\.venv\Scripts\python.exe scripts\Verify-RobotIntegration.py
```

## 安全说明

- 不提交任何运行期数据、设备凭证、私钥或模型密钥；`data/` 与 `*.db` 已在 `.gitignore` 中排除。
- 中台默认拒绝非 HTTPS 的写请求，并校验 `Origin`、请求大小与频率；生产请使用可信反向代理并正确透传 `Host` 与 `X-Forwarded-Proto`。
- 工具参数有白名单与长度限制；文件访问受授权路径约束；命令执行有超时与输出上限。
- `desktop.launch` 只接受本机绝对 `.exe` 路径或已注册的程序名，启动结果回传 `session_id` 与 `visible`，便于确认窗口是否真的出现在用户桌面。
- 审计事件（登记、撤销、恢复、任务、警告删除等）落库，可用于事后追溯。

## 文档

- [中台与机器人实现说明](docs/platform-and-robot-architecture.md)
- [通信协议](docs/protocol.md)
- [机器人安装](docs/robot-installation.md) / [Linux 机器人](docs/linux-robot.md)
- [自主监控中台](docs/autonomous-console.md) / [任务控制](docs/task-controls.md) / [执行历史](docs/execution-history.md)
- [警告列表与监控详情](docs/alert-monitoring.md) / [单次重启与自动登录](docs/one-time-desktop-login.md)

## 版本

0.5.1：新增 `desktop.launch` 桌面会话启动、警告删除、机器人恢复绑定，并补齐工具契约与可见性证据的回归测试。
