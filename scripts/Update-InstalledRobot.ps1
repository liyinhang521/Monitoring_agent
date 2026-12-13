#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Low')]
param(
    [string]$InstanceName = 'office01',
    [string]$PackageDirectory,
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')][string]$TargetVersion = '0.5.1',
    [ValidatePattern('^[A-Fa-f0-9]{64}$')][string]$ExpectedZipHash = '59c55054f1eccde2b59003e41414ff7272ddcc96415be492b22889162d608a12',
    [switch]$ValidateOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $PackageDirectory) { $PackageDirectory = Join-Path $projectRoot ('releases\Robot-' + $targetVersion + '-win-x64') }
$reportPath = Join-Path $projectRoot ('artifacts\robot-update-' + $InstanceName + '-' + $targetVersion + '.json')
$report = [ordered]@{
    version = $targetVersion; instance = $InstanceName; passed = $false
    started_utc = [DateTime]::UtcNow.ToString('o')
    actual_computer_reboot_performed = $false
    signature_mode = 'unsigned-development'
}
$serviceStopped = $false
$programChanged = $false
$backupFiles = @()
$newFiles = @()

function Write-UpdateReport {
    $report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $reportPath -Encoding UTF8
}

try {
    if ($InstanceName -cnotmatch '^[A-Za-z][A-Za-z0-9_-]{0,31}$') { throw 'Invalid robot instance name.' }
    $zipPath = Join-Path $projectRoot ('releases\Robot-' + $targetVersion + '-win-x64.zip')
    if ((Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash -ine $expectedZipHash) { throw 'Release ZIP differs from the verified build.' }
    $report.package_sha256 = $expectedZipHash
    $package = [IO.Path]::GetFullPath($PackageDirectory)
    # Verify the helper script before executing it with administrator privileges.
    $manifest = Get-Content -LiteralPath (Join-Path $package 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($zipPath)
    try {
        $entry = $archive.GetEntry('manifest.json')
        if (-not $entry) { throw 'Release manifest missing from ZIP.' }
        $reader = New-Object IO.StreamReader($entry.Open())
        try { $originalManifest = $reader.ReadToEnd() } finally { $reader.Dispose() }
        if ($originalManifest -cne (Get-Content -LiteralPath (Join-Path $package 'manifest.json') -Raw -Encoding UTF8)) { throw 'Extracted manifest differs from the verified ZIP.' }
    } finally { $archive.Dispose() }
    if ($manifest.format -ne 1 -or $manifest.product -ne 'MultiAgentRobot' -or $manifest.version -ne $targetVersion -or $manifest.runtime -ne 'win-x64' -or $manifest.signature_mode -ne 'unsigned-development') { throw 'Unsupported release manifest.' }
    $helper = @($manifest.files | Where-Object path -eq 'Install-Robot.ps1')
    if ($helper.Count -ne 1 -or (Get-FileHash -LiteralPath (Join-Path $package 'Install-Robot.ps1') -Algorithm SHA256).Hash -ine $helper[0].sha256) { throw 'Installer helper hash mismatch.' }
    . (Join-Path $package 'Install-Robot.ps1') -InstanceName $InstanceName -PackageDirectory $package -AllowUnsignedDevelopment
    $package = Assert-RobotLiteralPath $package $package
    Assert-RobotInstanceName $InstanceName
    $payload = @()
    $seen = @{}
    foreach ($file in $manifest.files) {
        $relative = [string]$file.path
        if ($relative -notmatch '^[A-Za-z0-9_./-]+$' -or $relative -match '(^|/)\.\.?(/|$)' -or $relative.StartsWith('/') -or $seen.ContainsKey($relative) -or [string]$file.sha256 -notmatch '^[A-Fa-f0-9]{64}$') { throw 'Unsafe or duplicate manifest entry.' }
        $seen[$relative] = $true
        $source = Assert-RobotLiteralPath (Join-Path $package $relative) (Join-Path $package $relative)
        if ((Get-Item -LiteralPath $source).Length -ne [long]$file.bytes -or (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ine $file.sha256) { throw 'Release payload hash or length mismatch.' }
        if ($relative.StartsWith('app/')) { $payload += [pscustomobject]@{ Source = $source; Relative = $relative.Substring(4); Hash = $file.sha256 } }
    }
    if (-not $seen.ContainsKey('app/ManagedRobot.exe') -or -not $seen.ContainsKey('app/ManagedRobot.dll')) { throw 'Robot program missing from release.' }
    foreach ($file in Get-ChildItem -LiteralPath $package -Recurse -Force) {
        $null = Assert-RobotLiteralPath $file.FullName $file.FullName
        if (-not $file.PSIsContainer) {
            $relative = $file.FullName.Substring($package.TrimEnd('\').Length + 1).Replace('\', '/')
            if ($relative -ne 'manifest.json' -and -not $seen.ContainsKey($relative)) { throw 'Unmanifested release file.' }
        }
    }
    $report.package_files_verified = $payload.Count
    if ($ValidateOnly) { $report.passed = $true; $report.validation_only = $true; return }
    Assert-RobotAdministrator
    $paths = Get-RobotInstallPaths $InstanceName
    $installed = Get-CimInstance Win32_Service -Filter ("Name='{0}'" -f $paths.Service)
    $expectedCommand = '"{0}" --config "{1}"' -f $paths.Executable, $paths.Config
    if (-not $installed -or $installed.PathName -cne $expectedCommand -or $installed.StartName -ne 'LocalSystem' -or $installed.StartMode -ne 'Auto') { throw 'Existing service does not match the expected robot instance.' }
    $identityPath = Assert-RobotProtectedFile (Join-Path $paths.State 'identity.bin')
    $null = Assert-RobotProtectedFile $paths.Config
    $config = Get-Content -LiteralPath $paths.Config -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($config.StateDirectory -ine $paths.State -or $config.ServiceName -cne $paths.Service) { throw 'Retained configuration does not match the robot instance.' }
    $report.central_url = [string]$config.CentralUrl
    $report.heartbeat_seconds = 5
    if ($config.PSObject.Properties['HeartbeatSeconds']) { $report.heartbeat_seconds = [int]$config.HeartbeatSeconds }
    $dllPath = Join-Path $paths.Install 'ManagedRobot.dll'
    $report.previous_version = [Reflection.AssemblyName]::GetAssemblyName($dllPath).Version.ToString(3)
    $report.state_files_before = @(Get-ChildItem -LiteralPath $paths.State -File | Where-Object { $_.Name -notmatch '-(wal|shm)$' } | Select-Object -ExpandProperty Name)
    Add-Type -AssemblyName System.Security
    $identityBytes = [Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($identityPath), $null, [Security.Cryptography.DataProtectionScope]::LocalMachine)
    try {
        $identityRecord = [Text.Encoding]::UTF8.GetString($identityBytes) | ConvertFrom-Json
        $report.robot_id = [string]$identityRecord.robot_id
        $identityRecord = $null
    } finally { [Array]::Clear($identityBytes, 0, $identityBytes.Length) }
    $configHash = (Get-FileHash -LiteralPath $paths.Config -Algorithm SHA256).Hash
    $identityHash = (Get-FileHash -LiteralPath $identityPath -Algorithm SHA256).Hash
    if (-not $PSCmdlet.ShouldProcess($paths.Service, 'Update robot program and restart its service, preserving configuration, identity and task state')) { $report.what_if = $true; return }
    $backup = Join-Path $paths.InstallRoot ('backup-' + $InstanceName + '-' + $report.previous_version + '-' + [Guid]::NewGuid().ToString('N'))
    $null = Assert-RobotLiteralPath $backup $backup
    $null = New-Item -ItemType Directory -Path $backup
    Set-RobotProtectedAcl $backup
    $report.backup_directory = $backup
    $report.stage = 'stopping_service'
    Write-UpdateReport
    Stop-Service -Name $paths.Service
    $serviceStopped = $true
    (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(60))
    # Complete the entire backup before replacing the first program file.
    foreach ($file in $payload) {
        $destination = Assert-RobotLiteralPath (Join-Path $paths.Install $file.Relative) (Join-Path $paths.Install $file.Relative)
        if (Test-Path -LiteralPath $destination -PathType Leaf) {
            $saved = Join-Path $backup $file.Relative
            $null = New-Item -ItemType Directory -Path (Split-Path -Parent $saved) -Force
            Copy-Item -LiteralPath $destination -Destination $saved
            if ((Get-FileHash -LiteralPath $saved -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash) { throw 'Backup file hash mismatch.' }
            $backupFiles += [pscustomobject]@{ Saved = $saved; Destination = $destination }
        }
    }
    $report.stage = 'updating_program'
    Write-UpdateReport
    foreach ($file in $payload) {
        $destination = Assert-RobotLiteralPath (Join-Path $paths.Install $file.Relative) (Join-Path $paths.Install $file.Relative)
        if (-not (Test-Path -LiteralPath $destination -PathType Leaf)) { $newFiles += $destination }
        $null = New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force
        if ((Get-FileHash -LiteralPath $file.Source -Algorithm SHA256).Hash -ine $file.Hash) { throw 'Release payload changed during update.' }
        $programChanged = $true
        Copy-Item -LiteralPath $file.Source -Destination $destination -Force
        Set-RobotProtectedAcl $destination
        if ((Get-FileHash -LiteralPath $destination -Algorithm SHA256).Hash -ine $file.Hash) { throw 'Installed program hash mismatch.' }
    }
    $report.installed_version = [Reflection.AssemblyName]::GetAssemblyName($dllPath).Version.ToString(3)
    if ($report.installed_version -ne $targetVersion) { throw 'Installed robot version mismatch.' }
    Start-Service -Name $paths.Service
    (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(30))
    Start-Sleep -Seconds 4
    $current = Get-CimInstance Win32_Service -Filter ("Name='{0}'" -f $paths.Service)
    $report.service_state = $current.State
    $report.service_start_mode = $current.StartMode
    $report.service_account = $current.StartName
    $report.process_id = $current.ProcessId
    if ($current.State -ne 'Running' -or $current.StartMode -ne 'Auto' -or $current.StartName -ne 'LocalSystem' -or $current.PathName -cne $expectedCommand) { throw 'Updated service verification failed.' }
    $report.configuration_retained = (Get-FileHash -LiteralPath $paths.Config -Algorithm SHA256).Hash -eq $configHash
    $report.identity_retained = (Get-FileHash -LiteralPath $identityPath -Algorithm SHA256).Hash -eq $identityHash
    $report.state_files_retained = @($report.state_files_before | Where-Object { -not (Test-Path -LiteralPath (Join-Path $paths.State $_) -PathType Leaf) }).Count -eq 0
    if (-not $report.configuration_retained -or -not $report.identity_retained -or -not $report.state_files_retained) { throw 'Retained robot state verification failed.' }
    $report.stage = 'installed'
    $report.passed = $true
    $report.heartbeat_verified = $false
    # Read only health check. A successful HTTP response alone is not heartbeat evidence.
    try {
        $request = [Net.HttpWebRequest]::Create(([string]$config.CentralUrl).TrimEnd('/') + '/health')
        $request.Timeout = 5000; $request.ReadWriteTimeout = 5000; $request.AllowAutoRedirect = $false; $request.Proxy = $null
        $response = $request.GetResponse()
        try {
            $reader = New-Object IO.StreamReader($response.GetResponseStream())
            try { $health = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
            $report.central_reachable = $health.ok -eq $true
            $report.central_version = [string]$health.version
        } finally { $response.Dispose() }
    } catch { $report.central_reachable = $false; $report.central_check_error = $_.Exception.GetType().Name }
    $logPath = Join-Path $paths.State 'robot.log'
    if (Test-Path -LiteralPath $logPath -PathType Leaf) {
        $report.robot_log_last_write_utc = (Get-Item -LiteralPath $logPath).LastWriteTimeUtc.ToString('o')
        $report.startup_observed = [bool](@(Get-Content -LiteralPath $logPath -Tail 15 | Where-Object { $_ -like '*Robot background service started*' }).Count)
    }
} catch {
    $report.passed = $false
    $report.failure = $_.Exception.Message
    if ($serviceStopped) {
        try {
            Stop-Service -Name $paths.Service -ErrorAction SilentlyContinue
            (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(60))
            if ($programChanged) {
                foreach ($file in $backupFiles) { Copy-Item -LiteralPath $file.Saved -Destination $file.Destination -Force; Set-RobotProtectedAcl $file.Destination }
                foreach ($path in $newFiles) {
                    $full = Assert-RobotLiteralPath $path $path
                    if (-not $full.StartsWith($paths.Install.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Rollback path outside robot installation.' }
                    if (Test-Path -LiteralPath $full -PathType Leaf) { Remove-Item -LiteralPath $full }
                }
            }
            Start-Service -Name $paths.Service
            (Get-Service -Name $paths.Service).WaitForStatus([ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(30))
            $report.previous_program_restored = $true
        } catch { $report.previous_program_restored = $false; $report.rollback_failure = $_.Exception.GetType().Name }
    }
    throw
} finally {
    $report.finished_utc = [DateTime]::UtcNow.ToString('o')
    if (-not $ValidateOnly -and -not $WhatIfPreference) { Write-UpdateReport }
    $report | ConvertTo-Json -Depth 8
}
