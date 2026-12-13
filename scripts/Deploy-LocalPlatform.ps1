#Requires -Version 5.1
[CmdletBinding()]
param([int]$Port = 8765, [string]$Version = '0.5.1')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$script = Join-Path $root 'scripts\run_server.py'
$data = Join-Path $root 'data'
$report = Join-Path $root ('artifacts\local-platform-' + $Version + '-deployment.json')
$backup = Join-Path $root ('artifacts\platform-' + $Version + '-backup-' + [Guid]::NewGuid().ToString('N'))
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $OutputEncoding
$env:PYTHONIOENCODING = 'utf-8'
$env:PLATFORM_DEPLOY_DATA = $data
$env:PLATFORM_DEPLOY_BACKUP = $backup
$env:PLATFORM_DEPLOY_VERSION = $Version
@'
import hashlib, json, os, sqlite3, subprocess
from pathlib import Path
data=Path(os.environ['PLATFORM_DEPLOY_DATA']); target=Path(os.environ['PLATFORM_DEPLOY_BACKUP'])
target.mkdir(parents=True)
account=os.environ['USERDOMAIN']+'\\'+os.environ['USERNAME']
subprocess.run(['icacls',str(target),'/inheritance:r','/grant:r',account+':(OI)(CI)F','*S-1-5-18:(OI)(CI)F'],check=True,capture_output=True)
for name in ['platform.db','agent-checkpoints.db']:
    source=data/name
    if source.exists():
        with sqlite3.connect(source) as src, sqlite3.connect(target/name) as dst: src.backup(dst)
with sqlite3.connect(data/'platform.db') as conn:
    baseline={kind: [(id,hashlib.sha256(body.encode()).hexdigest()) for id,body in conn.execute('SELECT id,body FROM records WHERE kind=?',(kind,))] for kind in ['settings','users','sessions','robot_profiles']}
(target/'baseline.json').write_text(json.dumps(baseline),encoding='utf-8')
'@ | & $python -
if ($LASTEXITCODE -ne 0) { throw 'Platform backup failed.' }
$listener = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
foreach ($item in $listener) {
    $process = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $item.OwningProcess)
    if (-not $process -or $process.CommandLine -notlike ('*' + $script + '*')) { throw 'Port is owned by a different application; leaving it running.' }
    Stop-Process -Id $item.OwningProcess -Force
}
$stdout = Join-Path $root ('artifacts\local-platform-' + $Version + '.stdout.log')
$stderr = Join-Path $root ('artifacts\local-platform-' + $Version + '.stderr.log')
$started = Start-Process -FilePath $python -WorkingDirectory $root -WindowStyle Hidden -ArgumentList @(('"' + $script + '"'), '--dev', '--port', [string]$Port, '--data-dir', ('"' + $data + '"')) -RedirectStandardOutput $stdout -RedirectStandardError $stderr -PassThru
$healthy = $false
for ($attempt=0; $attempt -lt 30; $attempt++) {
    try {
        $request = [Net.HttpWebRequest]::Create(('http://127.0.0.1:' + $Port + '/health')); $request.Proxy=$null; $request.Timeout=2000
        $response=$request.GetResponse()
        try { $reader=New-Object IO.StreamReader($response.GetResponseStream()); try { $health=$reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() } } finally { $response.Dispose() }
        if ($health.ok -and $health.version -eq $Version) { $healthy=$true; break }
    } catch { }
    Start-Sleep -Seconds 1
}
if (-not $healthy) { throw 'Updated platform did not pass health verification; protected backup is retained.' }
$env:PLATFORM_DEPLOY_REPORT=$report
@'
import json, os, sqlite3, hashlib
from pathlib import Path
data=Path(os.environ['PLATFORM_DEPLOY_DATA']); target=Path(os.environ['PLATFORM_DEPLOY_BACKUP'])
baseline=json.loads((target/'baseline.json').read_text())
with sqlite3.connect(data/'platform.db') as conn:
    retained=all(conn.execute('SELECT body FROM records WHERE kind=? AND id=?',(kind,id)).fetchone() and hashlib.sha256(conn.execute('SELECT body FROM records WHERE kind=? AND id=?',(kind,id)).fetchone()[0].encode()).hexdigest()==fingerprint for kind,rows in baseline.items() for id,fingerprint in rows)
report={'version':os.environ['PLATFORM_DEPLOY_VERSION'],'passed':retained,'model_users_sessions_profiles_retained':retained,'backup':str(target),'actual_computer_reboot_performed':False}
Path(os.environ['PLATFORM_DEPLOY_REPORT']).write_text(json.dumps(report,indent=2),encoding='utf-8')
print(json.dumps(report))
assert retained, 'Platform settings/account state changed during deployment'
'@ | & $python -
if ($LASTEXITCODE -ne 0) { throw 'Updated platform failed state-retention verification.' }
