# Monitoring Agent · 内网多 Agent 协作平台

用一句话描述目标，让分散在内网的电脑自己完成采集、诊断与处置——每一步都可授权、可追溯、可验证。

浏览器里输入 `@机器名 检查磁盘与服务状态`，中台把目标拆成受控步骤，机器人执行并把真实结果带回来。没有远程桌面、没有入站端口、没有"模型直接执行命令"的灰色地带。

## 为什么选择它

| 常见痛点 | 平台的做法 |
| :--- | :--- |
| 逐台登录、逐条敲命令，问题定位靠人跑 | 对话式下发，`@机器名` 或 `@all` 一次覆盖多台 |
| 自动化脚本权限过大，出事无从追溯 | 提议、授权、执行三层分离，全程审计留痕 |
| 声称"已执行"但结果不可信 | 成功、失败、结果未知分开表达，无法核实就不报成功 |
| 异常发现后又淹没在日志里 | 警告集中呈现，附恢复证据与最近执行结果 |
| 服务在后台跑，GUI 程序用户看不见 | 桌面会话启动工具，回传 `session_id` 与 `visible` |

## 核心能力

- **对话式运维**：自然语言描述目标，机器人自主选择工具并回答；支持 `@机器名`、`@all`。
- **受控工具集**：CPU 采样、进程清单（含会话号）、服务状态与启停、文件清单、日志尾部、文本读写、非交互命令、桌面启动、整机重启。
- **持续监控**：从对话生成监控任务与规则，异常自动修复，恢复必须有证据；支持暂停、继续、停止、删除。
- **警告与批复**：待处理、已恢复、已结束分组清晰；已确认或已恢复的警告可删除，删除写入审计。
- **执行历史**：按保留期查看任务、控制事件与工具指令，支持追踪同一批次的其他事件。
- **单次重启**：明确授权的整机重启，可选"仅下一次"自动登录，并核验目标桌面与临时配置清理。
- **机器人治理**：一次注册、随时撤销、可恢复绑定，支持重命名与设备分组。

## 架构

```
浏览器（React SPA）
   │ HTTPS（企业反向代理）
   ▼
中台 FastAPI ── SQLite
   │ 签名快照 / 心跳 / 指令回执
   ▼
机器人服务（LocalSystem / systemd，无入站端口）
   ├─ 受限工具执行
   ├─ 持续监控与自动修复
   └─ 桌面会话启动（用户令牌 → Session 1）
```

- **中台**：账号与权限、机器人登记、任务与规则、对话编排、模型网关、审计。
- **机器人**：心跳拉取指令、本地校验、执行、先落盘再回传，离线补报不重复执行。
- **控制台**：对话、机器人、任务、警告、批复与设置，全部读取真实 API。

## 技术栈

Python 3.12 · FastAPI · SQLite · cryptography（RSA 签名 + AES-GCM）· React 18 · Vite · TypeScript · .NET 10 · Windows SCM / systemd

## 快速开始

依赖：Windows x64、Python 3.12、Node.js 18+、.NET 10 SDK。

```powershell
& .\scripts\Prepare-Development.ps1
& .\scripts\Start-Platform.ps1 -OpenBrowser
```

中台默认监听 `http://127.0.0.1:8765`，首次访问创建管理员账号。也可手动启动：

```powershell
& .\.venv\Scripts\python.exe .\scripts\run_server.py --dev --port 8765
```

## 接入机器人

```powershell
# 生成开发包（开发包未做企业代码签名）
& .\scripts\Build-RobotPackage.ps1 -Version '0.5.1' -AllowUnsignedDevelopment

# 本机更新，保留身份、配置与任务状态
.\Update-Robot-ThisComputer.cmd
```

管理员在「机器人 → 密钥配置」生成一次性注册密钥，填写中台地址、机器人名称与设备组，复制接入配置完成安装。安装器配置 `LocalSystem` 身份、开机自启与崩溃恢复；机器人无托盘、无本地审批界面。Linux 终端使用 systemd 版本，详见 [Linux 机器人](docs/linux-robot.md)。

## 使用流程

1. 设置页保存模型连接与中台指令，测试连接。
2. 生成注册密钥，在目标电脑完成登记。
3. 用 `@机器名` 描述目标，机器人执行并回答。
4. 需要持续处理时说明周期与目标，生成监控任务与规则。
5. 在任务页查看进度，在警告页查看异常与恢复证据，在批复页处理人工决策。
6. 已撤销的机器人可在详情页「恢复绑定」，沿用原设备凭证恢复。

## 安全设计

- 机器人通过一次性注册密钥接入，登记后固定设备凭证与公钥；中台签名指令，机器人验签并检查租约。
- 工具参数白名单、路径解析校验、命令超时、输出上限、执行去重；写文件需原文件 SHA256 匹配。
- 模型密钥以 AES-GCM 加密保存在中台本地，接口只回显"是否已配置"，运行期数据与凭证不进入版本库。
- 登记、撤销、恢复、设置变更、任务与警告处理等事件全部落库，可回溯操作人与时间。
- 生产环境由批准的 HTTPS 反向代理终止 TLS，中台仅绑定本机端口。

## 测试

```powershell
& .\.venv\Scripts\python.exe -m pytest backend\tests -q
& 'C:\Program Files\dotnet\dotnet.exe' test robot\tests\Robot.Tests.csproj
Push-Location frontend; npm.cmd test; npm.cmd run build; Pop-Location
```

## 文档

- [平台架构与实现说明](docs/platform-and-robot-architecture.md)
- [通信协议](docs/protocol.md)
- [Agent 使用与工具边界](docs/agent-workspace.md)
- [自主监控中台](docs/autonomous-console.md) / [任务控制](docs/task-controls.md) / [执行历史](docs/execution-history.md)
- [警告列表与监控详情](docs/alert-monitoring.md) / [单次重启与自动登录](docs/one-time-desktop-login.md)
- [机器人安装](docs/robot-installation.md) / [Linux 机器人](docs/linux-robot.md)

## 版本

0.5.1：对话式运维、受控工具集、持续监控与自动修复、警告与批复、执行历史、单次重启与仅下一次自动登录、桌面会话启动、机器人撤销与恢复绑定。
