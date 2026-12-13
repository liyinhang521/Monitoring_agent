#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Medium')]
param(
    [string]$InstanceName = 'default',
    [switch]$RemoveState,
    [switch]$AllowUnsignedDevelopment,
    [string]$PublisherThumbprint
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$installer = Join-Path $PSScriptRoot 'Install-Robot.ps1'
if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) { throw 'Run the uninstaller from an intact extracted release package.' }

# Validate trust before loading code from the companion script.
foreach ($scriptPath in @($PSCommandPath, $installer)) {
    $signature = Get-AuthenticodeSignature -LiteralPath $scriptPath
    if ($AllowUnsignedDevelopment -and $signature.Status -in @('NotSigned', 'Valid')) { continue }
    if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate -or
        $PublisherThumbprint -notmatch '^[A-Fa-f0-9]{40}$' -or
        $signature.SignerCertificate.Thumbprint -ine $PublisherThumbprint) {
        throw 'Uninstallation requires the approved corporate publisher signature, or explicit AllowUnsignedDevelopment for unsigned development scripts.'
    }
}

# Load shared validators without invoking the installation entry point.
$requestedInstance = $InstanceName
$requestedPublisher = $PublisherThumbprint
$requestedDevelopment = $AllowUnsignedDevelopment
. $installer -InstanceName $requestedInstance
$InstanceName = $requestedInstance
$PublisherThumbprint = $requestedPublisher
$AllowUnsignedDevelopment = $requestedDevelopment
Assert-RobotAdministrator
$paths = Get-RobotInstallPaths $InstanceName
Assert-RobotPublisher $PSCommandPath ([bool]$AllowUnsignedDevelopment) $PublisherThumbprint
Assert-RobotPublisher $installer ([bool]$AllowUnsignedDevelopment) $PublisherThumbprint

function Assert-RobotRemovalTree {
    param([string]$Path, [string]$Expected)
    $null = Assert-RobotLiteralPath $Path $Expected
    if (Test-Path -LiteralPath $Path) {
        if (-not (Test-Path -LiteralPath $Path -PathType Container)) { throw 'Removal target is not a directory.' }
        foreach ($item in Get-ChildItem -LiteralPath $Path -Force -Recurse) {
            $null = Assert-RobotLiteralPath $item.FullName $item.FullName
            if (-not $item.FullName.StartsWith($Path.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Removal traversal escaped the fixed instance directory.'
            }
        }
    }
}

Assert-RobotRemovalTree $paths.Install $paths.Install
if ($RemoveState) { Assert-RobotRemovalTree $paths.State $paths.State }
$service = Get-Service -Name $paths.Service -ErrorAction SilentlyContinue
if ($service) {
    $installed = Get-CimInstance -ClassName Win32_Service -Filter ("Name='{0}'" -f $paths.Service)
    $expectedCommand = '"{0}" --config "{1}"' -f $paths.Executable, $paths.Config
    if ($installed.PathName -ne $expectedCommand -or $installed.StartName -ne 'LocalSystem') {
        throw 'Service identity or executable path differs from this fixed installation; refusing to change it.'
    }
}
$action = 'Stop and remove the robot service and its fixed program directory; retain protected state'
if ($RemoveState) { $action = 'Stop and remove the robot service, program directory AND explicitly selected protected state directory' }
if (-not $PSCmdlet.ShouldProcess($paths.Service, $action)) { return }

$paths = Get-RobotInstallPaths $InstanceName
if ($service) {
    # An authorized normal stop is distinct from an unexpected service failure.
    $sc = Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::System)) 'sc.exe'
    & $sc failureflag $paths.Service '0'
    if ($LASTEXITCODE -ne 0) { throw 'Could not disable recovery on non-crash service failures.' }
    if ($service.Status -ne 'Stopped') {
        $service.Stop()
        $service.WaitForStatus([ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(75))
    }
    $service.Dispose()
    & $sc delete $paths.Service
    if ($LASTEXITCODE -ne 0) { throw 'Service removal failed; files and state have been retained.' }
    $deadline = [DateTime]::UtcNow.AddSeconds(30)
    do {
        $remaining = Get-Service -Name $paths.Service -ErrorAction SilentlyContinue
        if (-not $remaining) { break }
        $remaining.Dispose()
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
    if ($remaining) { throw 'Service deletion is still pending. Close open service handles and rerun; files and state have been retained.' }
}
Assert-RobotRemovalTree $paths.Install $paths.Install
if (Test-Path -LiteralPath $paths.Install) { Remove-Item -LiteralPath $paths.Install -Recurse -Force }
if ($RemoveState) {
    Assert-RobotRemovalTree $paths.State $paths.State
    if (Test-Path -LiteralPath $paths.State) { Remove-Item -LiteralPath $paths.State -Recurse -Force }
}
[pscustomobject]@{ ServiceName = $paths.Service; ServiceRemoved = -not [bool](Get-Service -Name $paths.Service -ErrorAction SilentlyContinue); StateRetained = -not [bool]$RemoveState; StateDirectory = $paths.State }
