"""Bundle the built website, Python source and pinned dependencies; no identities/state."""
import hashlib
import json
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.5.1'


def main():
    index = ROOT / 'frontend/dist/index.html'
    if not index.exists():
        raise SystemExit('Build frontend first')
    files = [ROOT / 'README.md', ROOT / 'backend/requirements.txt', ROOT / 'backend/requirements-lock.txt']
    files += [ROOT / 'config/model-allowed-hosts.txt']
    files += list((ROOT / 'backend/platform_api').glob('*.py'))
    files += list((ROOT / 'frontend/dist').rglob('*'))
    files += [ROOT / 'scripts' / name for name in ('run_server.py', 'Prepare-Platform.ps1', 'Start-Platform.ps1')]
    files += [ROOT / 'docs' / name for name in ('protocol.md', 'development-validation.md', 'prd-acceptance-mapping.md', 'robot-installation.md', 'implementation-plan.md', 'reboot-command-fix.md')]
    files += [ROOT / 'docs/agent-workspace.md', ROOT / 'docs/autonomous-console.md', ROOT / 'docs/console-0.4.0-validation.md']
    files += [ROOT / 'docs/execution-history.md', ROOT / 'docs/platform-and-robot-architecture.md', ROOT / 'docs/task-controls.md', ROOT / 'docs/alert-monitoring.md', ROOT / 'docs/process-query-fix.md', ROOT / 'docs/linux-robot.md', ROOT / 'docs/console-0.5.0.md', ROOT / 'docs/one-time-desktop-login.md']
    files = sorted(p for p in files if p.is_file())
    for path in files:
        if path.suffix in ('.db', '.pem', '.key', '.pfx') or path.name in ('robot.json', 'identity.bin', '.env'):
            raise SystemExit('State/secret file cannot enter package')
    release = ROOT / 'releases'
    release.mkdir(exist_ok=True)
    archive = release / f'Platform-{VERSION}.zip'
    manifest = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    with zipfile.ZipFile(archive, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for path in files:
            bundle.write(path, path.relative_to(ROOT).as_posix())
        bundle.writestr('platform-manifest.json', json.dumps({'version': VERSION, 'files': manifest}, indent=2))
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        for name, expected in manifest.items():
            assert hashlib.sha256(bundle.read(name)).hexdigest() == expected
    sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
    (release / (archive.name + '.sha256')).write_text(sha256 + '  ' + archive.name + '\n', encoding='ascii')
    evidence = {'version': VERSION, 'file': archive.name, 'bytes': archive.stat().st_size, 'sha256': sha256, 'files': len(files), 'contains_python_runtime': False, 'contains_dependencies': False, 'contains_robot': False, 'credentials_included': False, 'deployment_verified': False}
    (release / (archive.name + '.build.json')).write_text(json.dumps(evidence, indent=2), encoding='utf-8')
    print(json.dumps(evidence, indent=2))


if __name__ == '__main__':
    main()
