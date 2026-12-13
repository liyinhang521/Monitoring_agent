#Requires -Version 5.1
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'Low')]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?$')]
    [string]$Version = '0.5.1',
    [string]$DotNetPath = 'C:\Program Files\dotnet\dotnet.exe',
    [switch]$AllowUnsignedDevelopment,
    [string]$SigningCertificateThumbprint,
    [string]$TimestampServer,
    [switch]$Overwrite
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$workspace = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$installerPath = Join-Path $PSScriptRoot 'Install-Robot.ps1'
# Load validation functions without invoking installation.
. $installerPath -AllowUnsignedDevelopment:$AllowUnsignedDevelopment

function Assert-RobotBuildTarget {
    param([string]$Path)
    $full = Assert-RobotLiteralPath $Path $Path
    if (-not $full.StartsWith($workspace.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Build output must remain inside the current workspace.'
    }
    return $full
}

function Assert-RobotNoBundledState {
    param([string]$Root)
    foreach ($file in Get-ChildItem -LiteralPath $Root -Force -Recurse) {
        $null = Assert-RobotLiteralPath $file.FullName $file.FullName
        if (-not $file.PSIsContainer -and
            ($file.Name -match '^(robot\.json|identity\.bin|\.env(?:\..*)?|appsettings(?:\..*)?\.json|.*enrollment.*|credentials?\..*|token\..*)$' -or
             $file.Extension -in @('.db', '.sqlite', '.sqlite3', '.pfx', '.key', '.pem'))) {
            throw 'Publish output contains configuration, credentials or robot state; refusing to bundle it.'
        }
    }
}

if (-not [Environment]::Is64BitOperatingSystem -or -not [Environment]::Is64BitProcess) {
    throw 'Package generation requires a 64-bit Windows PowerShell process.'
}
if ($AllowUnsignedDevelopment -and $SigningCertificateThumbprint) { throw 'Choose explicit unsigned development or corporate signing.' }
if (-not $AllowUnsignedDevelopment -and $SigningCertificateThumbprint -notmatch '^[A-Fa-f0-9]{40}$') {
    throw 'Provide SigningCertificateThumbprint for production, or explicit AllowUnsignedDevelopment for a development package.'
}
$certificate = $null
if (-not $AllowUnsignedDevelopment) {
    $certificatePath = 'Cert:\CurrentUser\My\' + $SigningCertificateThumbprint
    $certificate = Get-Item -LiteralPath $certificatePath
    if (-not $certificate.HasPrivateKey -or $certificate.NotAfter -le (Get-Date) -or $certificate.NotBefore -gt (Get-Date)) {
        throw 'Corporate signing certificate must be current and have an available private key.'
    }
    $enhancedKeyUsages = @($certificate.Extensions |
        Where-Object { $_ -is [Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension] } |
        ForEach-Object { $_.EnhancedKeyUsages })
    if (@($enhancedKeyUsages | Where-Object { $_.Value -eq '1.3.6.1.5.5.7.3.3' }).Count -eq 0) {
        throw 'Corporate certificate must explicitly permit code signing.'
    }
    $timestampUri = $null
    if (-not [Uri]::TryCreate($TimestampServer, [UriKind]::Absolute, [ref]$timestampUri) -or $timestampUri.Scheme -ne 'https') {
        throw 'A corporate-approved HTTPS TimestampServer is required for a production package.'
    }
}
$dotnet = Assert-RobotLiteralPath $DotNetPath $DotNetPath
if (-not (Test-Path -LiteralPath $dotnet -PathType Leaf)) { throw 'The configured .NET 10 SDK executable is missing.' }
$project = Join-Path $workspace 'robot\Robot.csproj'
$null = Assert-RobotLiteralPath $project $project
if (-not (Test-Path -LiteralPath $project -PathType Leaf)) { throw 'robot\Robot.csproj is missing.' }
$projectXml = [xml](Get-Content -LiteralPath $project -Raw)
if ($projectXml.Project.PropertyGroup.TargetFramework -ne 'net10.0-windows' -or
    $projectXml.Project.PropertyGroup.OutputType -ne 'WinExe' -or
    $projectXml.Project.PropertyGroup.AssemblyName -ne 'ManagedRobot') {
    throw 'Robot must publish ManagedRobot as a net10.0-windows WinExe.'
}
$releaseRoot = Assert-RobotBuildTarget (Join-Path $workspace 'releases')
$archive = Assert-RobotBuildTarget (Join-Path $releaseRoot "Robot-$Version-win-x64.zip")
$checksum = Assert-RobotBuildTarget ($archive + '.sha256')
$evidence = Assert-RobotBuildTarget ($archive + '.build.json')
foreach ($output in @($archive, $checksum, $evidence)) {
    if ((Test-Path -LiteralPath $output) -and -not $Overwrite) { throw 'Release already exists. Overwrite must be explicit.' }
}
if (-not $PSCmdlet.ShouldProcess($archive, 'Publish self-contained win-x64 robot, stage and optionally sign package, hash exact file bytes, and create ZIP')) { return }

$buildRoot = Assert-RobotBuildTarget (Join-Path $workspace 'artifacts\robot-packages')
$stage = Assert-RobotBuildTarget (Join-Path $buildRoot ($Version + '-' + [Guid]::NewGuid().ToString('N')))
$app = Assert-RobotBuildTarget (Join-Path $stage 'app')
foreach ($directory in @($releaseRoot, $buildRoot, $stage, $app)) {
    $null = Assert-RobotBuildTarget $directory
    $null = [IO.Directory]::CreateDirectory($directory)
}

& $dotnet publish $project --configuration Release --runtime win-x64 --self-contained true --output $app '-p:PublishSingleFile=false' '-p:DebugType=None' '-p:DebugSymbols=false' "-p:Version=$Version" '-p:EnableWindowsTargeting=true'
if ($LASTEXITCODE -ne 0) { throw 'Robot publish failed. No release ZIP has been created.' }
$executable = Join-Path $app 'ManagedRobot.exe'
if (-not (Test-Path -LiteralPath $executable -PathType Leaf)) { throw 'Publish produced no ManagedRobot.exe.' }
$peBytes = [IO.File]::ReadAllBytes($executable)
$peOffset = [BitConverter]::ToInt32($peBytes, 0x3c)
if ($peBytes.Length -lt ($peOffset + 94) -or [BitConverter]::ToUInt16($peBytes, $peOffset + 4) -ne 0x8664 -or
    [BitConverter]::ToUInt16($peBytes, $peOffset + 24 + 68) -ne 2) {
    throw 'Published executable is not an x64 Windows GUI subsystem binary.'
}
$runtimeConfig = Get-Content -LiteralPath (Join-Path $app 'ManagedRobot.runtimeconfig.json') -Raw | ConvertFrom-Json
if ($runtimeConfig.runtimeOptions.PSObject.Properties.Name -notcontains 'includedFrameworks' -or
    -not (Test-Path -LiteralPath (Join-Path $app 'coreclr.dll') -PathType Leaf) -or
    -not (Test-Path -LiteralPath (Join-Path $app 'hostpolicy.dll') -PathType Leaf)) {
    throw 'Published application does not contain the self-contained .NET runtime.'
}
Assert-RobotNoBundledState $app
foreach ($scriptName in @('Install-Robot.ps1', 'Uninstall-Robot.ps1')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $scriptName) -Destination (Join-Path $stage $scriptName)
}
$installationGuide = Join-Path $workspace 'docs\robot-installation.md'
if (-not (Test-Path -LiteralPath $installationGuide -PathType Leaf)) { throw 'docs\robot-installation.md is missing.' }
Copy-Item -LiteralPath $installationGuide -Destination (Join-Path $stage 'README.md')
Copy-Item -LiteralPath (Join-Path $workspace 'docs\agent-workspace.md') -Destination (Join-Path $stage 'agent-workspace.md')
Copy-Item -LiteralPath (Join-Path $workspace 'docs\autonomous-console.md') -Destination (Join-Path $stage 'autonomous-console.md')
Copy-Item -LiteralPath (Join-Path $workspace 'docs\platform-and-robot-architecture.md') -Destination (Join-Path $stage 'platform-and-robot-architecture.md')
Copy-Item -LiteralPath (Join-Path $workspace 'docs\one-time-desktop-login.md') -Destination (Join-Path $stage 'one-time-desktop-login.md')
if ($certificate) {
    foreach ($file in Get-ChildItem -LiteralPath $stage -File -Recurse) {
        if ($file.Extension -in @('.exe', '.dll', '.ps1')) {
            $signature = Set-AuthenticodeSignature -LiteralPath $file.FullName -Certificate $certificate -HashAlgorithm SHA256 -TimestampServer $TimestampServer
            if ($signature.Status -ne 'Valid') { throw 'Corporate Authenticode signing or trust verification failed; no release ZIP has been created.' }
            Assert-RobotPublisher $file.FullName $false $SigningCertificateThumbprint
        }
    }
}
$files = @()
foreach ($file in Get-ChildItem -LiteralPath $stage -File -Recurse | Sort-Object FullName) {
    $null = Assert-RobotBuildTarget $file.FullName
    $relative = $file.FullName.Substring($stage.Length + 1).Replace('\', '/')
    $files += [ordered]@{ path = $relative; bytes = $file.Length; sha256 = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant() }
}
$manifest = [ordered]@{
    format = 1; product = 'MultiAgentRobot'; version = $Version; runtime = 'win-x64'; self_contained = $true
    executable = 'app/ManagedRobot.exe'; binary_version = (Get-Item -LiteralPath $executable).VersionInfo.FileVersion
    build_utc = [DateTime]::UtcNow.ToString('o'); signature_mode = $(if ($certificate) { 'corporate-authenticode' } else { 'unsigned-development' })
    publisher_thumbprint = $(if ($certificate) { $certificate.Thumbprint } else { $null }); files = $files
}
$manifest | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $stage 'manifest.json') -Encoding UTF8
if ($certificate) {
    # Sign the manifest too, so runtime JSON and all other non-code bytes are authenticated.
    Add-Type -AssemblyName System.Security
    $manifestPath = Join-Path $stage 'manifest.json'
    $signaturePath = Join-Path $stage 'manifest.p7s'
    $content = New-Object Security.Cryptography.Pkcs.ContentInfo -ArgumentList (,[IO.File]::ReadAllBytes($manifestPath))
    $cms = New-Object Security.Cryptography.Pkcs.SignedCms -ArgumentList $content, $true
    $signer = New-Object Security.Cryptography.Pkcs.CmsSigner -ArgumentList $certificate
    $signer.DigestAlgorithm = New-Object Security.Cryptography.Oid('2.16.840.1.101.3.4.2.1')
    $signer.IncludeOption = [Security.Cryptography.X509Certificates.X509IncludeOption]::EndCertOnly
    $cms.ComputeSignature($signer, $true)
    [IO.File]::WriteAllBytes($signaturePath, $cms.Encode())
    Assert-RobotManifestSignature $manifestPath $signaturePath $SigningCertificateThumbprint
}
# Create the archive with literal .NET paths; no wildcard expansion or shell handoff.
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
if (Test-Path -LiteralPath $archive) {
    $null = Assert-RobotBuildTarget $archive
    Remove-Item -LiteralPath $archive -Force
}
$createdZip = [IO.Compression.ZipFile]::Open($archive, [IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($stagedFile in Get-ChildItem -LiteralPath $stage -File -Recurse | Sort-Object FullName) {
        $null = Assert-RobotBuildTarget $stagedFile.FullName
        $entryName = $stagedFile.FullName.Substring($stage.Length + 1).Replace('\', '/')
        $null = [IO.Compression.ZipFileExtensions]::CreateEntryFromFile($createdZip, $stagedFile.FullName, $entryName, [IO.Compression.CompressionLevel]::Optimal)
    }
} finally { $createdZip.Dispose() }
$expectedFiles = @{}
foreach ($entry in $files) { $expectedFiles[$entry.path] = $entry.sha256 }
$expectedFiles['manifest.json'] = (Get-FileHash -LiteralPath (Join-Path $stage 'manifest.json') -Algorithm SHA256).Hash.ToLowerInvariant()
if ($certificate) { $expectedFiles['manifest.p7s'] = (Get-FileHash -LiteralPath (Join-Path $stage 'manifest.p7s') -Algorithm SHA256).Hash.ToLowerInvariant() }
$zip = [IO.Compression.ZipFile]::OpenRead($archive)
try {
    $verifiedEntries = 0
    $seenPaths = @{}
    foreach ($entry in $zip.Entries) {
        if ($entry.FullName.EndsWith('/')) { continue }
        if ($entry.FullName.Contains('\') -or -not $expectedFiles.ContainsKey($entry.FullName)) { throw ('ZIP contains an unexpected or noncanonical file path: ' + $entry.FullName) }
        if ($seenPaths.ContainsKey($entry.FullName)) { throw 'ZIP contains a duplicate file path.' }
        $seenPaths[$entry.FullName] = $true
        $stream = $entry.Open()
        $sha = [Security.Cryptography.SHA256]::Create()
        try { $actualHash = [BitConverter]::ToString($sha.ComputeHash($stream)).Replace('-', '').ToLowerInvariant() }
        finally { $stream.Dispose(); $sha.Dispose() }
        if ($actualHash -ne $expectedFiles[$entry.FullName]) { throw 'ZIP entry bytes differ from the staged manifest.' }
        $verifiedEntries++
    }
    if ($verifiedEntries -ne $expectedFiles.Count) { throw 'ZIP does not contain the complete staged package.' }
} finally { $zip.Dispose() }
$archiveInfo = Get-Item -LiteralPath $archive
$archiveHash = (Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash.ToLowerInvariant()
"$archiveHash  $($archiveInfo.Name)" | Set-Content -LiteralPath $checksum -Encoding ASCII
$result = [ordered]@{
    package = $archiveInfo.Name; bytes = $archiveInfo.Length; sha256 = $archiveHash; version = $Version
    runtime = 'win-x64'; self_contained = $true; stage_directory = $stage
    built_utc = [DateTime]::UtcNow.ToString('o'); signature_mode = $manifest.signature_mode
    publisher_thumbprint = $manifest.publisher_thumbprint; payload_files = $files.Count
    gui_subsystem_verified = $true; archive_manifest_verified = $true; archive_normalized_paths_verified = $true; archive_file_entries = $verifiedEntries
    service_installation_tested = $false; cold_boot_tested = $false; computer_reboot_tested = $false
}
$result | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $evidence -Encoding UTF8
[pscustomobject]$result
