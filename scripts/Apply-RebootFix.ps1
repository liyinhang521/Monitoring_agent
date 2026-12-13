#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Low')]
param(
    [string]$InstanceName = 'office01',
    [string]$PackageDirectory = (Join-Path (Split-Path -Parent $PSScriptRoot) 'releases\Robot-0.1.1-win-x64'),
    [switch]$ValidateOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
. (Join-Path $PSScriptRoot 'Install-Robot.ps1') -InstanceName $InstanceName -PackageDirectory $PackageDirectory -AllowUnsignedDevelopment
Assert-RobotInstanceName $InstanceName
$projectRoot = Split-Path -Parent $PSScriptRoot
$reportPath = Join-Path $projectRoot 'artifacts\robot-reboot-fix-installation.json'
$report = [ordered]@{ version = '0.1.1'; instance = $InstanceName; passed = $false; actual_computer_reboot_performed = $false }
$serviceStopped = $false
$backupFiles = @()
$newFiles = @()
try {
    $package = Assert-RobotLiteralPath $PackageDirectory $PackageDirectory
    $manifest = Get-Content -LiteralPath (Join-Path $package 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.product -ne 'MultiAgentRobot' -or $manifest.version -ne '0.1.1' -or $manifest.signature_mode -ne 'unsigned-development') { throw 'Expected the locally built 0.1.1 development package.' }
    $payload = @()
    foreach ($entry in $manifest.files) {
        $relative = [string]$entry.path
        if ($relative -match '\\|(^|/)\.\.(/|$)|^/|:' -or -not $relative) { throw 'Unsafe package path.' }
        $source = Assert-RobotLiteralPath (Join-Path $package $relative) (Join-Path $package $relative)
        if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ine $entry.sha256) { throw 'Package file hash mismatch.' }
        if ($relative.StartsWith('app/')) { $payload += [pscustomobject]@{ Source = $source; Relative = $relative.Substring(4); Hash = $entry.sha256 } }
    }
    if (-not ($payload | Where-Object Relative -eq 'ManagedRobot.exe')) { throw 'Robot executable missing.' }
    $report.package_files_verified = $payload.Count
    if ($ValidateOnly) { $report.passed = $true; $report.validation_only = $true; return }
    Assert-RobotAdministrator
    $paths = Get-RobotInstallPaths $InstanceName
    $installed = Get-CimInstance Win32_Service -Filter ("Name='{0}'" -f $paths.Service)
    $expectedCommand = '"{0}" --config "{1}"' -f $paths.Executable, $paths.Config
    if (-not $installed -or $installed.PathName -ne $expectedCommand -or $installed.StartName -ne 'LocalSystem' -or $installed.StartMode -ne 'Auto') { throw 'Existing service identity, path or startup does not match this robot instance.' }
    if (-not $PSCmdlet.ShouldProcess($paths.Service, 'Update only robot program files and restart the existing service, retaining identity and task state')) { return }
    $identityPath = Join-Path $paths.State 'identity.bin'
    $configHash = (Get-FileHash -LiteralPath $paths.Config -Algorithm SHA256).Hash
    $identityHash = (Get-FileHash -LiteralPath $identityPath -Algorithm SHA256).Hash
    $backup = Join-Path $paths.InstallRoot ('backup-' + $InstanceName + '-' + [Guid]::NewGuid().ToString('N'))
    $null = Assert-RobotLiteralPath $backup $backup
    $null = New-Item -ItemType Directory -Path $backup
    Set-RobotProtectedAcl $backup
    Stop-Service -Name $paths.Service
    $serviceStopped = $true
    (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(60))
    foreach ($file in $payload) {
        $destination = Assert-RobotLiteralPath (Join-Path $paths.Install $file.Relative) (Join-Path $paths.Install $file.Relative)
        $saved = Join-Path $backup $file.Relative
        if (Test-Path -LiteralPath $destination -PathType Leaf) {
            $null = New-Item -ItemType Directory -Path (Split-Path -Parent $saved) -Force
            Copy-Item -LiteralPath $destination -Destination $saved
            $backupFiles += [pscustomobject]@{ Saved = $saved; Destination = $destination }
        } else {
            $newFiles += $destination
        }
    }
    foreach ($file in $payload) {
        $destination = Assert-RobotLiteralPath (Join-Path $paths.Install $file.Relative) (Join-Path $paths.Install $file.Relative)
        $null = New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force
        Copy-Item -LiteralPath $file.Source -Destination $destination -Force
        Set-RobotProtectedAcl $destination
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ine $file.Hash) { throw 'Installed program hash mismatch.' }
    }
    Start-Service -Name $paths.Service
    (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(30))
    $report.configuration_retained = (Get-FileHash -LiteralPath $paths.Config -Algorithm SHA256).Hash -eq $configHash
    $report.identity_retained = (Get-FileHash -LiteralPath $identityPath -Algorithm SHA256).Hash -eq $identityHash
    if (-not $report.configuration_retained -or -not $report.identity_retained) { throw 'Retained configuration or identity changed unexpectedly.' }
    $report.service_state = 'Running'
    $report.backup_directory = $backup
    $report.passed = $true
} catch {
    $report.failure = $_.Exception.Message
    if ($serviceStopped) {
        try {
            Stop-Service -Name $paths.Service -ErrorAction SilentlyContinue
            (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(60))
            foreach ($file in $backupFiles) { Copy-Item -LiteralPath $file.Saved -Destination $file.Destination -Force }
            foreach ($path in $newFiles) {
                $null = Assert-RobotLiteralPath $path $path
                if (Test-Path -LiteralPath $path -PathType Leaf) { Remove-Item -LiteralPath $path }
            }
            Start-Service -Name $paths.Service
            (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(30))
            $report.previous_program_restored = $true
        } catch { $report.previous_program_restored = $false }
    }
    throw
} finally {
    if (-not $ValidateOnly) { $report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $reportPath -Encoding UTF8 }
    $report | ConvertTo-Json -Depth 5
}
