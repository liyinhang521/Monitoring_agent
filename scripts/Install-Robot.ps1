#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Medium')]
param(
    [string]$InstanceName = 'default',
    [string]$PackageDirectory = $PSScriptRoot,
    [string]$JSONEnrollmentFile,
    [string]$CentralUrl,
    [System.Security.SecureString]$EnrollmentToken,
    [string]$Name,
    [switch]$AllowLoopbackHttp,
    [switch]$AllowUnsignedDevelopment,
    [switch]$UseRetainedConfiguration,
    [string]$PublisherThumbprint
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Assert-RobotInstanceName {
    param([string]$Value)
    if ($Value -cnotmatch '^[A-Za-z][A-Za-z0-9_-]{0,31}$' -or
        $Value -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$') {
        throw 'InstanceName must be 1-32 ASCII letters, digits, underscore or hyphen, start with a letter, and not be a reserved Windows name.'
    }
}

function Assert-RobotLiteralPath {
    param([string]$Path, [string]$ExpectedPath)
    $full = [System.IO.Path]::GetFullPath($Path)
    $expected = [System.IO.Path]::GetFullPath($ExpectedPath)
    if ($full -notmatch '^[A-Za-z]:\\' -or $full.Substring(2).Contains(':') -or
        -not [string]::Equals($full.TrimEnd('\'), $expected.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Resolved path is outside the approved absolute target.'
    }
    $cursor = $full
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'Reparse points are not allowed in package, installation or state paths.'
            }
            $resolved = (Resolve-Path -LiteralPath $cursor).ProviderPath
            if (-not [string]::Equals($resolved.TrimEnd('\'), $cursor.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase)) {
                throw 'Literal path resolution differs from the approved target.'
            }
        }
        $parent = [System.IO.Path]::GetDirectoryName($cursor.TrimEnd('\'))
        if (-not $parent -or $parent -eq $cursor) { break }
        $cursor = $parent
    }
    return $full
}

function Get-RobotInstallPaths {
    param([string]$Instance)
    Assert-RobotInstanceName $Instance
    $programFiles = [Environment]::GetFolderPath([Environment+SpecialFolder]::ProgramFiles)
    $programData = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)
    if (-not $programFiles -or -not $programData) { throw 'Windows system folders are unavailable.' }
    $installRoot = Join-Path $programFiles 'MultiAgentRobot'
    $stateRoot = Join-Path $programData 'MultiAgentRobot'
    $install = Join-Path $installRoot $Instance
    $state = Join-Path $stateRoot $Instance
    [pscustomobject]@{
        InstallRoot = Assert-RobotLiteralPath $installRoot $installRoot
        StateRoot = Assert-RobotLiteralPath $stateRoot $stateRoot
        Install = Assert-RobotLiteralPath $install $install
        State = Assert-RobotLiteralPath $state $state
        Config = Join-Path $state 'robot.json'
        Executable = Join-Path $install 'ManagedRobot.exe'
        Service = "MultiAgentRobot-$Instance"
    }
}

function Assert-RobotAdministrator {
    if (-not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
        throw 'Run 64-bit Windows PowerShell on 64-bit Windows.'
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'An already elevated administrator session is required. This installer never requests UAC elevation.'
    }
}

function Assert-RobotProtectedFile {
    param([string]$Path)
    $full = Assert-RobotLiteralPath $Path $Path
    if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { throw 'Protected enrollment file does not exist.' }
    $acl = Get-Acl -LiteralPath $full
    $allowed = @('S-1-5-18', 'S-1-5-32-544')
    if ($allowed -notcontains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) {
        throw 'Enrollment file owner must be SYSTEM or BUILTIN\Administrators.'
    }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $allowed -notcontains $rule.IdentityReference.Value) {
            throw 'Enrollment file must grant access only to SYSTEM and BUILTIN\Administrators.'
        }
    }
    return $full
}

function Set-RobotProtectedAcl {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'Refusing ACL changes on a reparse point.' }
    if ($item.PSIsContainer) {
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $inheritance = [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit'
    } else {
        $acl = New-Object Security.AccessControl.FileSecurity
        $inheritance = [Security.AccessControl.InheritanceFlags]::None
    }
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner((New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')))
    foreach ($sid in @('S-1-5-18', 'S-1-5-32-544')) {
        $rule = New-Object Security.AccessControl.FileSystemAccessRule(
            (New-Object Security.Principal.SecurityIdentifier($sid)),
            [Security.AccessControl.FileSystemRights]::FullControl,
            $inheritance, [Security.AccessControl.PropagationFlags]::None,
            [Security.AccessControl.AccessControlType]::Allow)
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $Path -AclObject $acl
}

function Assert-RobotCentralUrl {
    param([string]$Value, [bool]$AllowHttp)
    $uri = $null
    if (-not [Uri]::TryCreate($Value, [UriKind]::Absolute, [ref]$uri) -or
        $uri.UserInfo -or $uri.Query -or $uri.Fragment -or $uri.AbsolutePath -ne '/' -or
        ($uri.Scheme -ne 'https' -and -not ($AllowHttp -and $uri.Scheme -eq 'http' -and $uri.IsLoopback))) {
        throw 'CentralUrl must be an HTTPS origin without credentials, path, query or fragment. Explicit AllowLoopbackHttp permits only a local HTTP origin.'
    }
    return $uri.AbsoluteUri.TrimEnd('/')
}

function Assert-RobotPublisher {
    param([string]$Path, [bool]$AllowUnsigned, [string]$Thumbprint)
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($AllowUnsigned -and $signature.Status -in @('NotSigned', 'Valid')) { return }
    if ($signature.Status -ne 'Valid' -or -not $signature.SignerCertificate) {
        throw 'Package executable or script has no valid Authenticode signature. Unsigned development packages require explicit AllowUnsignedDevelopment.'
    }
    if ($Thumbprint -notmatch '^[A-Fa-f0-9]{40}$' -or
        $signature.SignerCertificate.Thumbprint -ine $Thumbprint) {
        throw 'Authenticode signer does not match the explicitly approved corporate publisher certificate.'
    }
}

function Assert-RobotManifestSignature {
    param([string]$ManifestPath, [string]$SignaturePath, [string]$Thumbprint)
    if (-not (Test-Path -LiteralPath $SignaturePath -PathType Leaf)) {
        throw 'Production package is missing its detached corporate manifest signature.'
    }
    $null = Assert-RobotLiteralPath $SignaturePath $SignaturePath
    Add-Type -AssemblyName System.Security
    $content = New-Object Security.Cryptography.Pkcs.ContentInfo -ArgumentList (,[IO.File]::ReadAllBytes($ManifestPath))
    $cms = New-Object Security.Cryptography.Pkcs.SignedCms -ArgumentList $content, $true
    $cms.Decode([IO.File]::ReadAllBytes($SignaturePath))
    $cms.CheckSignature($false)
    if ($cms.SignerInfos.Count -ne 1 -or -not $cms.SignerInfos[0].Certificate -or
        $cms.SignerInfos[0].Certificate.Thumbprint -ine $Thumbprint -or
        $cms.SignerInfos[0].DigestAlgorithm.Value -ne '2.16.840.1.101.3.4.2.1') {
        throw 'Manifest signature is not from the explicitly approved corporate publisher.'
    }
}

# Dot sourcing exposes validation functions for read-only verification only.
if ($MyInvocation.InvocationName -eq '.') { return }

Assert-RobotAdministrator
$paths = Get-RobotInstallPaths $InstanceName
$package = Assert-RobotLiteralPath $PackageDirectory $PackageDirectory
if (-not (Test-Path -LiteralPath $package -PathType Container)) { throw 'Extract the release ZIP before installing.' }
if (-not $AllowUnsignedDevelopment -and $PublisherThumbprint -notmatch '^[A-Fa-f0-9]{40}$') {
    throw 'Production installation requires PublisherThumbprint from the corporate release approval.'
}
Assert-RobotPublisher $PSCommandPath ([bool]$AllowUnsignedDevelopment) $PublisherThumbprint
$manifestPath = Join-Path $package 'manifest.json'
$null = Assert-RobotLiteralPath $manifestPath $manifestPath
if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { throw 'Package manifest.json is missing.' }
$manifestSignaturePath = Join-Path $package 'manifest.p7s'
if (-not $AllowUnsignedDevelopment) {
    Assert-RobotManifestSignature $manifestPath $manifestSignaturePath $PublisherThumbprint
}
$manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if ($manifest.format -ne 1 -or $manifest.product -ne 'MultiAgentRobot' -or $manifest.runtime -ne 'win-x64') {
    throw 'Unsupported robot package manifest.'
}
$seen = @{}
$payload = @()
foreach ($entry in $manifest.files) {
    $relative = [string]$entry.path
    if ($relative -notmatch '^(app/[A-Za-z0-9_./-]+|Install-Robot\.ps1|Uninstall-Robot\.ps1|[A-Za-z0-9][A-Za-z0-9_-]*\.md)$' -or
        $relative -match '(^|/)\.\.?(/|$)' -or $seen.ContainsKey($relative) -or
        [string]$entry.sha256 -notmatch '^[A-Fa-f0-9]{64}$') { throw 'Unsafe or duplicate package manifest entry.' }
    $seen[$relative] = $true
    $source = Join-Path $package $relative.Replace('/', '\')
    $null = Assert-RobotLiteralPath $source $source
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw 'A manifested package file is missing.' }
    $file = Get-Item -LiteralPath $source
    if ($file.Length -ne [long]$entry.bytes -or (Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ine $entry.sha256) {
        throw 'Package bytes differ from the release hash manifest.'
    }
    if ($relative.StartsWith('app/')) {
        if ($file.Extension -in @('.exe', '.dll', '.ps1')) {
            Assert-RobotPublisher $source ([bool]$AllowUnsignedDevelopment) $PublisherThumbprint
        }
        $payload += [pscustomobject]@{ Source = $source; Relative = $relative.Substring(4).Replace('/', '\') }
    } elseif ($file.Extension -eq '.ps1') {
        Assert-RobotPublisher $source ([bool]$AllowUnsignedDevelopment) $PublisherThumbprint
    }
}
if (-not $seen.ContainsKey('app/ManagedRobot.exe') -or -not $seen.ContainsKey('Install-Robot.ps1') -or
    -not $seen.ContainsKey('Uninstall-Robot.ps1')) { throw 'Package has no complete robot and installer payload.' }
foreach ($file in Get-ChildItem -LiteralPath $package -Force -Recurse) {
    $null = Assert-RobotLiteralPath $file.FullName $file.FullName
    if (-not $file.PSIsContainer) {
        $relative = $file.FullName.Substring($package.TrimEnd('\').Length + 1).Replace('\', '/')
        if ($relative -ne 'manifest.json' -and
            -not ($relative -eq 'manifest.p7s' -and (Test-Path -LiteralPath $manifestSignaturePath -PathType Leaf)) -and
            -not $seen.ContainsKey($relative)) { throw 'Unmanifested package file is not allowed.' }
    }
}
if (Get-Service -Name $paths.Service -ErrorAction SilentlyContinue) { throw 'Service already exists. Uninstall while preserving state before reinstalling.' }
if (Test-Path -LiteralPath $paths.Install) { throw 'Installation directory already exists; automatic overwrites are not supported.' }
if ((Test-Path -LiteralPath $paths.Config) -and -not $UseRetainedConfiguration) {
    throw 'Retained robot.json exists. Explicit UseRetainedConfiguration is required to reuse the protected identity and configuration.'
}

$tokenText = $null
try {
    if ($UseRetainedConfiguration) {
        if ($JSONEnrollmentFile -or $CentralUrl -or $EnrollmentToken -or $Name -or $AllowLoopbackHttp) {
            throw 'Retained configuration cannot be combined with new enrollment arguments.'
        }
        $null = Assert-RobotProtectedFile $paths.Config
        $retained = Get-Content -LiteralPath $paths.Config -Raw | ConvertFrom-Json
        foreach ($property in $retained.PSObject.Properties.Name) {
            if ($property -notin @('CentralUrl', 'EnrollmentToken', 'StateDirectory', 'AllowLoopbackHttp', 'ServiceName', 'Name', 'HeartbeatSeconds', 'MaxConcurrency', 'MaxCacheBytes')) {
                throw 'Unsupported retained robot configuration field.'
            }
        }
        $null = Assert-RobotLiteralPath ([string]$retained.StateDirectory) $paths.State
        if ([string]$retained.ServiceName -ne $paths.Service) { throw 'Retained configuration service name does not match this instance.' }
        $null = Assert-RobotCentralUrl ([string]$retained.CentralUrl) ([bool]$retained.AllowLoopbackHttp)
        $null = Assert-RobotProtectedFile (Join-Path $paths.State 'identity.bin')
        $config = [ordered]@{}
        foreach ($property in $retained.PSObject.Properties) { $config[$property.Name] = $property.Value }
    } elseif ($JSONEnrollmentFile) {
        if ($CentralUrl -or $EnrollmentToken -or $Name) { throw 'Use either JSONEnrollmentFile or explicit enrollment arguments.' }
        $protectedPath = Assert-RobotProtectedFile $JSONEnrollmentFile
        $enrollment = Get-Content -LiteralPath $protectedPath -Raw | ConvertFrom-Json
        foreach ($property in $enrollment.PSObject.Properties.Name) {
            if ($property -notin @('CentralUrl', 'EnrollmentToken', 'Name')) { throw 'Unknown enrollment JSON property.' }
        }
        $CentralUrl = [string]$enrollment.CentralUrl
        $tokenText = [string]$enrollment.EnrollmentToken
        if ($enrollment.PSObject.Properties.Name -contains 'Name') { $Name = [string]$enrollment.Name }
    } elseif ($EnrollmentToken) {
        $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($EnrollmentToken)
        try { $tokenText = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    }
    if (-not $UseRetainedConfiguration) {
        $normalizedUrl = Assert-RobotCentralUrl $CentralUrl ([bool]$AllowLoopbackHttp)
        if ([string]::IsNullOrWhiteSpace($tokenText) -or $tokenText.Length -gt 4096 -or $tokenText -match '[\r\n]') {
            throw 'A nonempty central enrollment token is required; it is never printed.'
        }
        if ($Name -and ($Name.Length -gt 128 -or $Name -match '[\r\n]')) { throw 'Robot display name must be at most 128 characters without line breaks.' }
        $config = [ordered]@{ CentralUrl = $normalizedUrl; EnrollmentToken = $tokenText; StateDirectory = $paths.State; AllowLoopbackHttp = [bool]$AllowLoopbackHttp; ServiceName = $paths.Service }
        if ($Name) { $config.Name = $Name }
    }
    if (-not $PSCmdlet.ShouldProcess($paths.Service, "Install robot into $($paths.Install), protect $($paths.State), configure LocalSystem Automatic service, and start service")) { return }

    # Recheck fixed destinations immediately before every set of mutations.
    $paths = Get-RobotInstallPaths $InstanceName
    foreach ($directory in @($paths.InstallRoot, $paths.StateRoot, $paths.Install, $paths.State)) {
        $null = Assert-RobotLiteralPath $directory $directory
        if (-not (Test-Path -LiteralPath $directory)) { $null = [IO.Directory]::CreateDirectory($directory) }
        Set-RobotProtectedAcl $directory
    }
    foreach ($file in $payload) {
        $destination = Join-Path $paths.Install $file.Relative
        $null = Assert-RobotLiteralPath $destination $destination
        $parent = Split-Path -Parent $destination
        if (-not (Test-Path -LiteralPath $parent)) { $null = [IO.Directory]::CreateDirectory($parent) }
        Copy-Item -LiteralPath $file.Source -Destination $destination
        Set-RobotProtectedAcl $destination
    }
    $null = Assert-RobotLiteralPath $paths.Config $paths.Config
    $config | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $paths.Config -Encoding UTF8
    Set-RobotProtectedAcl $paths.Config
    $serviceCommand = '"{0}" --config "{1}"' -f $paths.Executable, $paths.Config
    $null = New-Service -Name $paths.Service -DisplayName "Multi Agent Robot ($InstanceName)" -BinaryPathName $serviceCommand -StartupType Automatic -Description 'Managed internal agent; human authorization belongs to the central platform.'
    $sc = Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::System)) 'sc.exe'
    & $sc failure $paths.Service 'reset=' '86400' 'actions=' 'restart/60000/restart/120000/restart/300000'
    if ($LASTEXITCODE -ne 0) { throw 'SCM restart-only failure action configuration failed.' }
    & $sc failureflag $paths.Service '1'
    if ($LASTEXITCODE -ne 0) { throw 'SCM failure flag configuration failed.' }
    Start-Service -Name $paths.Service
    $service = Get-Service -Name $paths.Service
    $service.WaitForStatus([ServiceProcess.ServiceControllerStatus]::Running, [TimeSpan]::FromSeconds(30))
    $service.Refresh()
    $installed = Get-CimInstance -ClassName Win32_Service -Filter ("Name='{0}'" -f $paths.Service)
    if ($service.Status -ne 'Running' -or $installed.StartMode -ne 'Auto' -or $installed.StartName -ne 'LocalSystem' -or $installed.PathName -ne $serviceCommand) {
        throw 'Installed service did not verify as Running, Automatic, LocalSystem with the approved binary path.'
    }
    [pscustomobject]@{ ServiceName = $paths.Service; Status = [string]$service.Status; Startup = $installed.StartMode; Identity = $installed.StartName; InstallDirectory = $paths.Install; StateDirectory = $paths.State; ProductionSignatureRequired = -not [bool]$AllowUnsignedDevelopment }
} finally {
    $tokenText = $null
    $EnrollmentToken = $null
    if (Get-Variable -Name config -ErrorAction SilentlyContinue) { $config.EnrollmentToken = $null }
    if (Get-Variable -Name enrollment -ErrorAction SilentlyContinue) { $enrollment = $null }
}
