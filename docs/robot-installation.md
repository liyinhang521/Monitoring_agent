# Windows Robot 安装与分发

当前机器人应用及安装包版本为 **0.4.1**。安装包名为 `Robot-0.4.1-win-x64.zip`，应用为 `ManagedRobot.exe`。包采用 .NET 10 自包含的 Windows x64 发布方式，目标电脑不需要另外安装 .NET Runtime。新增独立 Agent 工具循环与 `@` 对话功能见 [Agent 对话工作台说明](agent-workspace.md)。目标操作系统、公司端点防护、证书信任和集中分发策略仍须在实际公司环境验收。

## 本次交付与验证边界

开发包由以下命令生成：

```powershell
& 'D:\Project\mulit_agent\scripts\Build-RobotPackage.ps1' -Version '0.4.1' -AllowUnsignedDevelopment
```

输出在 `D:\Project\mulit_agent\releases`：

- `Robot-0.4.1-win-x64.zip`：应用、安装脚本、卸载脚本、README 和逐文件 SHA-256 清单。
- `Robot-0.4.1-win-x64.zip.sha256`：最终 ZIP 的 SHA-256。
- `Robot-0.4.1-win-x64.zip.build.json`：最终 ZIP 精确字节数、SHA-256、版本、文件数、签名状态和验证边界。

构建目录保留在 `artifacts\robot-packages\<版本>-<唯一编号>`，便于检查实际发布文件。重复构建已有版本需要显式 `-Overwrite`，它只覆盖当前工作区 `releases` 内该版本的三个输出文件，不递归删除其他目录。

**上述开发构建命令生成的是未签名开发包，需要安装时显式指定 `-AllowUnsignedDevelopment`，不能视为已签名生产包。** 自包含运行时、GUI 子系统、ZIP 路径与逐文件清单的验证结果写入 `build.json`。实际联调与本机更新结果以本次验证报告为准。本机更新会重启机器人服务，保留原身份和任务状态；不执行整机重启。

安装必须通过已提升权限的管理员部署环境或公司集中分发工具进行。目标主机的 ACL、服务身份、启动与恢复策略应在部署后核验。

## 服务和固定目录

| 项目 | 默认实例 | 其他实例 |
| --- | --- | --- |
| 服务名 | `MultiAgentRobot-default` | `MultiAgentRobot-<InstanceName>` |
| 服务身份 | `LocalSystem` | `LocalSystem` |
| 服务启动 | `Automatic` | `Automatic` |
| 程序目录 | `C:\Program Files\MultiAgentRobot\default` | `%ProgramFiles%\MultiAgentRobot\<InstanceName>` |
| 状态目录 | `C:\ProgramData\MultiAgentRobot\default` | `%ProgramData%\MultiAgentRobot\<InstanceName>` |
| 配置 | 状态目录内 `robot.json` | 状态目录内 `robot.json` |
| 设备身份 | 状态目录内 `identity.bin` | 状态目录内 `identity.bin` |

实际根目录使用 Windows 系统目录 API 获取，不接收调用方自定义安装或状态路径。实例名只能包含 1–32 个 ASCII 字母、数字、下划线或连字符，首字符必须是字母；拒绝 Windows 保留名称、路径分隔符、通配符和目录穿越。安装、卸载前核对绝对路径与真实解析结果，路径中任何重解析点／联接／符号链接均拒绝。

程序、状态、配置目录和文件的权限限制为 `SYSTEM` 与 `BUILTIN\Administrators`。机器人通过 `--config "<绝对 robot.json 路径>"` 启动；`ServiceName` 在 JSON 中配置。安装器不更改用户登录启动项、不自动提权、不调用 UAC，也不创建用户桌面组件。

SCM 失败恢复固定为：计数重置周期 86400 秒，第一次异常后 60 秒重启服务，第二次 120 秒，后续 300 秒；所有动作均为 `restart` 服务。失败恢复绝不配置成重启操作系统。卸载先关闭非崩溃错误恢复，再正常停止并删除服务。正常维护停止、异常退出及恢复行为需要实机验证。

## 安装前由集中分发侧准备

1. 使用已有的 64 位、已提升权限的 Windows PowerShell 5.1 或集中部署运行上下文。未提升权限时脚本直接报错退出，不请求当地批准；不要通过脚本临时弹出提权窗口。
2. 在中台取得该设备的一次性注册令牌。生产中台必须是 HTTPS 的根地址，例如 `https://agents.company.example`，不接受用户名、密码、路径、查询串或片段。开发时只有显式 `-AllowLoopbackHttp` 才允许 `http://127.0.0.1:8765` 等本机地址；这不能连接另一台电脑的 HTTP 中台。
3. 从批准的分发渠道获得 ZIP 的 SHA-256。检查后再解压到无重解析点的管理员受控目录；逐文件 manifest 会在安装时再次检查。
4. 生产中另行取得批准的企业代码签名证书指纹。指纹必须从独立的公司发布批准记录取得，不从 ZIP 自身推导信任。

以下检查中的 `<从批准渠道取得的64位SHA256>` 必须替换为真实的批准值：

```powershell
$zip = 'C:\Deploy\Robot-0.4.1-win-x64.zip'
$approvedHash = '<从批准渠道取得的64位SHA256>'
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ine $approvedHash) {
    throw 'ZIP hash differs from the approved release.'
}
Expand-Archive -LiteralPath $zip -DestinationPath 'C:\Deploy\Robot-0.4.1' -ErrorAction Stop
```

## 通过受保护 JSON 注册

推荐由集中分发工具写入 ACL 受保护的 JSON 文件，避免将令牌放入进程命令行、PowerShell 历史和部署日志。文件仅接受以下三个属性，`Name` 可省略：

```json
{
  "CentralUrl": "https://agents.company.example",
  "EnrollmentToken": "<一次性注册令牌>",
  "Name": "Office-PC-001"
}
```

JSON 文件必须由 `SYSTEM` 或 `BUILTIN\Administrators` 所有，允许访问的主体也只能是这两者。集中分发侧可在已受保护的目录内创建文件，再应用下面的 ACL。此命令只是部署示例，开发验证没有在主机上创建含真实令牌的文件：

```powershell
$enrollmentFile = 'C:\Deploy\Protected\office01-enrollment.json'
$acl = New-Object Security.AccessControl.FileSecurity
$acl.SetAccessRuleProtection($true, $false)
$acl.SetOwner((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')))
foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
    $rule = New-Object Security.AccessControl.FileSystemAccessRule(
        (New-Object Security.Principal.SecurityIdentifier($sid)),
        [Security.AccessControl.FileSystemRights]::FullControl,
        [Security.AccessControl.AccessControlType]::Allow)
    $acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $enrollmentFile -AclObject $acl
```

生产安装命令要求已签名的应用与脚本，以及明确的企业证书指纹：

```powershell
& 'C:\Deploy\Robot-0.4.1\Install-Robot.ps1' `
    -InstanceName 'office01' `
    -JSONEnrollmentFile 'C:\Deploy\Protected\office01-enrollment.json' `
    -PublisherThumbprint '<批准企业证书的40位指纹>'
```

未签名开发包在隔离试验设备上安装的命令：

```powershell
& 'C:\Deploy\Robot-0.4.1\Install-Robot.ps1' `
    -InstanceName 'office01' `
    -JSONEnrollmentFile 'C:\Deploy\Protected\office01-enrollment.json' `
    -AllowUnsignedDevelopment
```

`-WhatIf` 会运行只读的签名、清单、目录、配置及输入校验，展示拟安装服务和目录后返回，不创建目录、不写入凭证、不配置 SCM、不启动服务。管理员前置条件和真实包校验仍然生效。

## 显式参数注册

安装脚本也接受 `-CentralUrl`、`-EnrollmentToken` 和可选 `-Name`。`EnrollmentToken` 类型为 `SecureString`，必须由集中部署工具的秘密存储提供。下面的变量由分发工具填充；示例没有交互式 `Read-Host`、没有字面令牌，也没有自行提权：

```powershell
# $deploymentToken 是集中分发工具提供的 SecureString。
& 'C:\Deploy\Robot-0.4.1\Install-Robot.ps1' `
    -InstanceName 'office01' `
    -CentralUrl 'https://agents.company.example' `
    -EnrollmentToken $deploymentToken `
    -Name 'Office-PC-001' `
    -PublisherThumbprint '<批准企业证书的40位指纹>'
```

不能同时传入 JSON 文件与显式注册参数。安装器不打印令牌；首次注册前令牌只存在于受保护的 `robot.json` 和管理侧提供的源 JSON／秘密存储中。机器人成功注册并保存 DPAPI 设备身份后，会原子替换配置以清除本机注册令牌，并保留原配置 ACL。注册源 JSON 的生命周期由集中分发侧负责，确认注册成功后删除或按公司秘密管理规则处理；安装器不会擅自删除调用方文件。

## 安装成功检查

安装脚本只有在 `Get-Service` 确认 `Running`，且 `Win32_Service` 确认 `StartMode=Auto`、`StartName=LocalSystem` 和预期完整二进制启动路径后才返回安装结果。服务运行状态只证明 SCM 服务已启动，不能代替中台注册、在线心跳或任务成功。

```powershell
Get-Service -Name 'MultiAgentRobot-office01'
Get-CimInstance -ClassName Win32_Service -Filter "Name='MultiAgentRobot-office01'" |
    Select-Object Name, State, StartMode, StartName, PathName
Get-Acl -LiteralPath 'C:\ProgramData\MultiAgentRobot\office01\robot.json' |
    Select-Object Owner, AccessToString
```

在中台核对设备身份、注册结果、心跳和任务执行证据。冷启动、无用户登录、锁屏／注销、网络离线、恢复、系统防护策略及静默性验收必须在批准的真实 Windows 设备上进行。不要把一次服务 `Running`、API 成功或断线作为冷启动／整机重启成功证据。

## 卸载与保留身份后重装

默认卸载移除当前实例服务和固定 Program Files 目录，保留 ProgramData 状态、设备身份、任务检查点和配置。运行命令本身授权移除该实例程序文件；其他实例和用户目录不在移除范围。

```powershell
& 'C:\Deploy\Robot-0.4.1\Uninstall-Robot.ps1' `
    -InstanceName 'office01' `
    -PublisherThumbprint '<批准企业证书的40位指纹>'
```

开发包卸载时同样必须显式 `-AllowUnsignedDevelopment`。卸载支持 `-WhatIf`。只有明确追加 `-RemoveState` 才递归删除该实例固定 ProgramData 状态目录；先在中台停用／撤销设备并按公司规则处理需要保留的数据。若服务二进制路径或身份不匹配、目录含重解析点或服务删除仍未完成，脚本拒绝继续删除文件。

保留状态后的同机重装不重新注册、不覆盖设备身份，需要显式 `-UseRetainedConfiguration`：

```powershell
& 'C:\Deploy\Robot-0.4.1\Install-Robot.ps1' `
    -InstanceName 'office01' `
    -UseRetainedConfiguration `
    -PublisherThumbprint '<批准企业证书的40位指纹>'
```

重装要求受保护的 `robot.json` 与 `identity.bin` 存在，配置的状态目录和服务名与当前实例严格匹配，不能混入新注册参数。DPAPI LocalMachine 身份不能作为跨电脑迁移凭证。当前包不执行就地自动升级或回退；升级流程是批准的新包验证、停止／卸载保留状态、同机重装，再核验服务和中台状态。失败时保留现场和状态，查明原因后处理，不能通过强制删除恢复身份。

## 生产签名构建

使用公司发布身份的 CurrentUser 证书存储中有私钥、处于有效期且具备 Code Signing EKU 的企业证书。私钥不得放入仓库、ZIP 或构建日志。构建参数示例：

```powershell
& 'D:\Project\mulit_agent\scripts\Build-RobotPackage.ps1' `
    -SigningCertificateThumbprint '<企业代码签名证书40位指纹>' `
    -TimestampServer 'https://timestamp.company.example'
```

构建脚本对包内所有 `.exe`、`.dll` 和安装／卸载 `.ps1` 使用 SHA-256 Authenticode 签名并验证签名状态和企业指纹，然后生成逐文件清单。生产包还包含清单的企业 CMS 分离签名 `manifest.p7s`，覆盖运行时 JSON 等非可执行文件的摘要；安装器在解析清单前验证该签名、证书链及批准企业指纹，再检查所有文件的确切字节。签名计算要求无交互私钥访问，不能弹出私钥确认窗口。生产安装也逐个验证代码文件的有效 Authenticode 签名及固定企业指纹；不能通过修改 manifest 把未签名代码升级为可信代码。CMS 清单签名不包含时间戳，安装时其证书须仍有效；企业证书到期或轮换后应按公司发布流程重新签名／发布，不应绕过校验。整体 ZIP 的批准摘要需要从独立受控渠道取得；ZIP 自身的 `.sha256` 不是信任根。

当前仓库没有企业代码签名私钥或发布证书，本次未执行生产签名，也未验证企业证书链、时间戳服务或公司集中分发工具。生产签名和实机安装验收完成后才能作为生产交付。
