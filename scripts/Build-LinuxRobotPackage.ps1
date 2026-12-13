#Requires -Version 5.1
[CmdletBinding()]
param([ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')][string]$Version = '0.5.1')
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$dotnet = 'C:\Program Files\dotnet\dotnet.exe'
$python = Join-Path $root 'work\clean-venv\Scripts\python.exe'
$stage = Join-Path $root ("releases\Robot-$Version-linux-x64")
$archive = $stage + '.tar.gz'
if (Test-Path -LiteralPath $archive) { throw 'Linux release already exists; use a new version.' }
if (Test-Path -LiteralPath $stage) { throw 'Linux staging directory already exists; inspect it before rebuilding.' }
$null = New-Item -ItemType Directory -Path $stage
$app = Join-Path $stage 'app'
& $dotnet publish (Join-Path $root 'robot-linux\Robot.Linux.csproj') -c Release -r linux-x64 --self-contained true -o $app '-p:PublishSingleFile=false' '-p:DebugType=None' '-p:DebugSymbols=false' "-p:Version=$Version" --nologo
if ($LASTEXITCODE -ne 0) { throw 'Linux cross-publish failed.' }
foreach ($name in @('install.sh', 'install.py', 'uninstall.sh')) { Copy-Item -LiteralPath (Join-Path $PSScriptRoot ('linux\' + $name)) -Destination (Join-Path $stage $name) }
Copy-Item -LiteralPath (Join-Path $root 'docs\linux-robot.md') -Destination (Join-Path $stage 'README.md')
$env:LINUX_PACKAGE_STAGE = $stage
$env:LINUX_PACKAGE_VERSION = $Version
$OutputEncoding = [Text.UTF8Encoding]::new($false)
@'
import hashlib,json,os,tarfile
from pathlib import Path
stage=Path(os.environ['LINUX_PACKAGE_STAGE']); version=os.environ['LINUX_PACKAGE_VERSION']
exe=(stage/'app/ManagedRobot').read_bytes()
assert exe[:5]==b'\x7fELF\x02' and exe[18:20]==b'\x3e\x00', 'Not x64 Linux ELF'
for required in ['libcoreclr.so','libhostpolicy.so','ManagedRobot.dll','ManagedRobot.runtimeconfig.json','libe_sqlite3.so']:
 assert (stage/'app'/required).is_file(), required
files=[]
for path in sorted(stage.rglob('*')):
 if not path.is_file(): continue
 name=path.relative_to(stage).as_posix()
 assert path.name not in ['robot.json','identity.bin','.env'] and path.suffix not in ['.db','.pem','.pfx','.key'], 'Bundled state prohibited'
 files.append(dict(path=name,bytes=path.stat().st_size,sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
manifest=dict(format=1,product='MultiAgentRobot',version=version,runtime='linux-x64',self_contained=True,signature_mode='unsigned-development',executable='app/ManagedRobot',files=files)
(stage/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf-8')
archive=Path(str(stage)+'.tar.gz')
with tarfile.open(archive,'w:gz') as tar:
 for path in sorted(stage.rglob('*')):
  info=tar.gettarinfo(str(path),arcname=stage.name+'/'+path.relative_to(stage).as_posix())
  info.uid=info.gid=0; info.uname=info.gname='root'
  info.mode=0o755 if path.is_dir() or path.suffix=='.sh' or path.name=='ManagedRobot' else 0o644
  if path.is_file():
   with path.open('rb') as stream: tar.addfile(info,stream)
  else: tar.addfile(info)
expected={f['path']:f['sha256'] for f in files}; expected['manifest.json']=hashlib.sha256((stage/'manifest.json').read_bytes()).hexdigest()
with tarfile.open(archive,'r:gz') as tar:
 actual={}
 for member in tar.getmembers():
  assert not member.issym() and not member.islnk(), 'Link in release'
  if member.isfile():
   name=member.name.removeprefix(stage.name+'/'); assert name not in actual
   actual[name]=hashlib.sha256(tar.extractfile(member).read()).hexdigest()
 assert actual==expected, 'Archive bytes differ from staged package'
checksum=hashlib.sha256(archive.read_bytes()).hexdigest()
Path(str(archive)+'.sha256').write_text(checksum+'  '+archive.name+'\n',encoding='utf-8')
report=dict(passed=True,version=version,runtime='linux-x64',archive=str(archive),sha256=checksum,files_verified=len(expected),linux_native_execution_verified=False,actual_computer_reboot_performed=False)
Path(str(archive)+'.build.json').write_text(json.dumps(report,indent=2),encoding='utf-8');print(json.dumps(report))
'@ | & $python -X utf8 -
if ($LASTEXITCODE -ne 0) { throw 'Linux release verification failed.' }
& $python (Join-Path $stage 'install.py') --validate-only
if ($LASTEXITCODE -ne 0) { throw 'Linux installer package validation failed.' }
