# 自主监控中台 0.4.0 验证

日期：2026-12-12。本次交付为现有 Python、React 和 .NET 框架上的修改，尚未安装到现有机器人服务。

## 本次修改

- 单一左栏，新聊天、任务、警告、批复，设置齿轮位于左下角；用户消息靠右，机器人回复靠左，平铺列表展示。
- 机器人上报异常、自动修正状态及恢复证据，中台持续检查心跳和任务超时。
- 监控修正需要三条有效只读观察结果，跨度至少 30 秒；旧版本、旧控制序号和上一轮观察结果不算本轮恢复。
- CPU、业务服务停止、来源任务失败和执行异常分别保留证据；人工确认与恢复分开。
- 聊天受阻进入集中批复，同意重试重新检查原授权，拒绝关闭任务；持续任务的异常与恢复报告回到原聊天。
- SMTP 配置、密码加密、异常与恢复邮件、三次有界重试、部分收件人重试和发送中断待确认状态。
- 最近五条单次指令记录，保留完整后端历史；显式强制重启指令的网络重试保持同一请求标识。

## 验证证据

| 项目 | 结果 | 证据 |
| --- | --- | --- |
| 后端完整回归 | 90 项通过 | `artifacts/console-0.4.0/backend-tests.txt` |
| 机器人 .NET 测试 | 49 项通过 | `dotnet test robot/tests/Robot.Tests.csproj --no-restore --verbosity quiet` 本次输出，重启为替身 |
| 前端单元测试 | 10 项通过 | `npm test` 本次输出 |
| 前端构建 | TypeScript 与 Vite 构建通过 | `frontend/dist`，生成后才构建网站 ZIP |
| 浏览器 | 7 个不同测试场景通过 | workspace、model-settings、operations 两个场景和 reboot-cards 三个场景；报告位于 `artifacts/console-0.4.0` |
| 两个真实 Windows 机器人 | 6 个检查通过 | `artifacts/agent-workspace-338e45ce3e/report.json`；模型为确定性测试适配器，同一 Windows 主机的两个隔离进程 |
| 五种只读工具和持续任务 | 8 个检查通过 | `artifacts/robot-integration-20261212T060425Z-b5f4e7/validation.json`；包含签名更新、暂停、恢复、停止、进程重启与去重 |
| 网站精确 ZIP | 独立启动、清单、资源字节和未登录拒绝通过 | `artifacts/platform-package-validation-0.4.0.json` |
| 机器人开发包 | 自包含运行时、GUI 子系统、ZIP 路径及逐文件清单通过 | `releases/Robot-0.4.0-win-x64.zip.build.json` |

桌面和 390px 手机布局检查没有页面横向溢出。界面截图在 `artifacts/console-0.4.0`。截图中的设备、邮件和任务由浏览器测试模拟；真实机器人结果以两个独立联调报告为准。

## 部署与验收边界

只读检查发现本机 `MultiAgentRobot-office01` 为 Running、Auto、LocalSystem。受保护程序目录拒绝当前会话读取版本，因此没有确认其安装版本；本次未替换该服务。

开发包未进行企业代码签名。邮件测试使用模拟 SMTP，不向真实邮箱发送。没有执行真实整机重启、强制关闭应用、SCM 安装或冷启动；实际 SMTP、无人登录启动、企业模型和长期运行需在目标试点环境验收。

自动修正限于已有授权下的监控脚本。业务服务和文件等操作继续遵守原任务授权，不能因为发现异常而自动获得额外权限。
