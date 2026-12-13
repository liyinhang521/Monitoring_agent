"""Verify the exact website ZIP in an isolated directory without creating accounts."""
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid
import zipfile

import httpx

ROOT = Path(__file__).resolve().parents[1]


def main():
    archive = ROOT / 'releases/Platform-0.5.1.zip'
    run_dir = ROOT / 'work' / ('platform-package-check-' + uuid.uuid4().hex[:10])
    run_dir.mkdir(parents=True)
    report = {'package': archive.name, 'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(), 'checks': [], 'accounts_created': False, 'external_deployment_performed': False}
    with zipfile.ZipFile(archive) as bundle:
        names = bundle.namelist()
        assert len(names) == len(set(names)), 'Duplicate ZIP entry'
        for name in names:
            relative = Path(name)
            assert not relative.is_absolute() and '..' not in relative.parts and '\\' not in name, 'Unsafe ZIP path'
        manifest = json.loads(bundle.read('platform-manifest.json'))
        assert set(names) == set(manifest['files']) | {'platform-manifest.json'}, 'Unexpected ZIP content'
        for name, expected in manifest['files'].items():
            assert hashlib.sha256(bundle.read(name)).hexdigest() == expected, 'Manifest byte mismatch'
        bundle.extractall(run_dir)
    report['checks'].append('exact_archive_manifest_and_safe_paths')
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        port = reservation.getsockname()[1]
    log = (run_dir / 'startup.log').open('w', encoding='utf-8')
    server = subprocess.Popen([sys.executable, str(run_dir / 'scripts/run_server.py'), '--dev', '--port', str(port)], cwd=run_dir, stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=10, trust_env=False) as web:
            deadline = time.monotonic() + 60
            while True:
                assert server.poll() is None, 'Package server exited before startup'
                try:
                    if web.get('/health').status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                if time.monotonic() >= deadline:
                    raise AssertionError('Package server startup timeout')
                time.sleep(0.5)
            assert web.get('/health').json() == {'ok': True, 'version': manifest['version']}
            assert web.get('/api/bootstrap').json()['initialized'] is False
            assert web.get('/api/robots').status_code == 401
            report['checks'].append('isolated_startup_bootstrap_and_unauthenticated_rejection')
            homepage = web.get('/')
            assert homepage.status_code == 200 and '<div id="root"></div>' in homepage.text
            assets = list((run_dir / 'frontend/dist/assets').glob('*'))
            assert assets
            for asset in assets:
                response = web.get('/assets/' + asset.name)
                assert response.status_code == 200 and response.content == asset.read_bytes()
            report['checks'].append('built_homepage_and_exact_static_asset_bytes')
            assert 'frame-ancestors' in homepage.headers['content-security-policy']
            report['checks'].append('security_headers_present')
            report['passed'] = True
    except Exception as exc:
        report.update(passed=False, failure=f'{type(exc).__name__}: {exc}')
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
        log.close()
        evidence = ROOT / 'artifacts/platform-package-validation-0.5.1.json'
        evidence.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2))
    return 0 if report.get('passed') else 1


if __name__ == '__main__':
    raise SystemExit(main())
