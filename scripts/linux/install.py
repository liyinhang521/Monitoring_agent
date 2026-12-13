#!/usr/bin/env python3
"""Install/update a verified local package. Enrollment secrets never enter argv."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tempfile
from urllib.parse import urlparse


def no_links(path):
    for item in (path, *path.parents):
        if item.is_symlink():
            raise ValueError(f'Symbolic link prohibited: {item}')


def secure_directory(path):
    no_links(path)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.stat().st_uid != 0:
        raise ValueError(f'Directory must be root-owned: {path}')
    path.chmod(0o700)


def atomic_text(path, text):
    no_links(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.robot-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def verify_package(package):
    no_links(package)
    manifest = json.loads((package / 'manifest.json').read_text(encoding='utf-8-sig'))
    if (manifest.get('product'), manifest.get('runtime'), manifest.get('format')) != ('MultiAgentRobot', 'linux-x64', 1):
        raise ValueError('Unsupported Linux robot package')
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', manifest.get('version', '')):
        raise ValueError('Invalid package version')
    expected = set()
    for item in manifest['files']:
        name = item['path']
        if not re.fullmatch(r'[A-Za-z0-9_./-]+', name) or name.startswith('/') or any(part in ('.', '..') for part in name.split('/')) or name in expected:
            raise ValueError('Unsafe or duplicate manifest entry')
        target = package / name
        no_links(target)
        if not target.is_file() or target.stat().st_size != item['bytes'] or hashlib.sha256(target.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError(f'Package checksum mismatch: {name}')
        expected.add(name)
    actual = {p.relative_to(package).as_posix() for p in package.rglob('*') if p.is_file() or p.is_symlink()}
    if actual != expected | {'manifest.json'} or 'app/ManagedRobot' not in expected:
        raise ValueError('Package inventory differs from manifest')
    executable = (package / 'app/ManagedRobot').read_bytes()[:20]
    if executable[:5] != b'\x7fELF\x02' or executable[18:20] != b'\x3e\x00':
        raise ValueError('Executable must be Linux x64 ELF')
    return manifest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--instance', default='office01')
    parser.add_argument('--central-url')
    parser.add_argument('--enrollment-token-file', type=Path)
    parser.add_argument('--name')
    parser.add_argument('--allow-loopback-http', action='store_true')
    parser.add_argument('--update', action='store_true')
    parser.add_argument('--validate-only', action='store_true')
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,31}', args.instance):
        raise ValueError('Invalid instance name')
    package = Path(__file__).absolute().parent
    manifest = verify_package(package)
    if args.validate_only:
        print(json.dumps({'passed': True, 'version': manifest['version'], 'runtime': 'linux-x64', 'installation_performed': False}))
        return
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or os.geteuid() != 0 or not Path('/run/systemd/system').is_dir():
        raise ValueError('Installation requires Ubuntu/Debian x64 with systemd, as root')
    if not Path('/bin/bash').is_file() or not Path('/usr/bin/systemctl').is_file():
        raise ValueError('Bash and systemctl are required')
    for library in ('ManagedRobot', 'libcoreclr.so', 'libSystem.Native.so', 'libSystem.Security.Cryptography.Native.OpenSsl.so', 'libSystem.Globalization.Native.so'):
        result = subprocess.run(['ldd', str(package / 'app' / library)], capture_output=True, text=True)
        if result.returncode != 0 or 'not found' in result.stdout:
            raise ValueError('Required OS libraries are missing; see README.md: ' + library)
    instance = args.instance
    install = Path('/opt/multiagent-robot') / instance
    config_dir = Path('/etc/multiagent-robot') / instance
    state = Path('/var/lib/multiagent-robot') / instance
    config_path = config_dir / 'robot.json'
    service = f'multiagent-robot-{instance}.service'
    unit_path = Path('/etc/systemd/system') / service
    for directory in (install, config_dir, state):
        secure_directory(directory)
    no_links(config_path)
    if args.update:
        if not config_path.is_file():
            raise ValueError('No existing installation; run initial installation first')
        if any((args.central_url, args.enrollment_token_file, args.name, args.allow_loopback_http)):
            raise ValueError('Update preserves identity and configuration; omit enrollment options')
        config = json.loads(config_path.read_text())
        if config.get('StateDirectory') != str(state) or config.get('ServiceName') != service:
            raise ValueError('Existing configuration does not match instance')
    else:
        if config_path.exists() or (state / 'identity.bin').exists():
            raise ValueError('Instance already exists; use --update to retain identity')
        url = urlparse(args.central_url or '')
        loopback = url.hostname in ('localhost', '127.0.0.1', '::1')
        if url.scheme != 'https' and not (args.allow_loopback_http and loopback and url.scheme == 'http') or not url.hostname or url.username or url.password:
            raise ValueError('Central URL requires HTTPS, or explicit loopback HTTP')
        if not args.enrollment_token_file:
            raise ValueError('Initial installation requires --enrollment-token-file')
        no_links(args.enrollment_token_file)
        fd = os.open(args.enrollment_token_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            secret_stat = os.fstat(fd)
            if not stat.S_ISREG(secret_stat.st_mode) or secret_stat.st_uid != 0 or secret_stat.st_mode & 0o077 or secret_stat.st_size > 4096:
                raise ValueError('Enrollment token file must be root-owned, mode 0600, at most 4096 bytes')
            with os.fdopen(fd, 'r', encoding='utf-8', closefd=False) as stream:
                token = stream.read().strip()
        finally:
            os.close(fd)
        if not token:
            raise ValueError('Enrollment token is empty')
        config = {'CentralUrl': args.central_url.rstrip('/'), 'EnrollmentToken': token, 'StateDirectory': str(state), 'AllowLoopbackHttp': args.allow_loopback_http, 'ServiceName': service, 'HeartbeatSeconds': 5, 'MaxConcurrency': 5}
        if args.name:
            config['Name'] = args.name
    releases = install / 'releases'
    secure_directory(releases)
    destination = releases / manifest['version']
    if destination.exists():
        raise ValueError('This version is already staged; refusing to overwrite release')
    shutil.copytree(package / 'app', destination, symlinks=False)
    for path in destination.rglob('*'):
        path.chmod(0o700 if path.is_dir() or path.name == 'ManagedRobot' else 0o600)
    destination.chmod(0o700)
    current = install / 'current'
    previous = None
    if current.is_symlink():
        previous = current.resolve(strict=True)
        if not previous.is_relative_to(releases):
            raise ValueError('Existing release link points outside instance')
    elif current.exists():
        raise ValueError('Existing current path is not a release link')
    def activate(target):
        link = install / ('.current-' + next(tempfile._get_candidate_names()))
        link.symlink_to(target, target_is_directory=True)
        os.replace(link, current)
    def systemctl(*commands):
        subprocess.run(['/usr/bin/systemctl', '--no-ask-password', *commands], check=True, timeout=90)
    if args.update:
        systemctl('stop', service)
    try:
        if not args.update:
            atomic_text(config_path, json.dumps(config, ensure_ascii=False, indent=2))
        activate(destination)
        unit = f'''[Unit]
Description=MultiAgent background robot ({instance})
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
Type=simple
User=root
UMask=0077
ExecStart={current}/ManagedRobot --config {config_path}
WorkingDirectory={state}
Restart=on-failure
RestartSec=5
TimeoutStopSec=75
KillMode=control-group
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
'''
        atomic_text(unit_path, unit)
        systemctl('daemon-reload')
        systemctl('enable', service)
        systemctl('start', service)
        subprocess.run(['/usr/bin/systemctl', 'is-active', '--quiet', service], check=True)
    except Exception:
        systemctl('stop', service)
        if previous:
            activate(previous)
            systemctl('start', service)
        raise
    print(json.dumps({'installed': True, 'version': manifest['version'], 'service': service, 'config': str(config_path), 'state': str(state), 'identity_retained': args.update, 'computer_reboot_performed': False}))
    print('Verify robot heartbeat/version in the central console. Local systemd activation alone does not verify connectivity.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'Installation failed: {type(exc).__name__}: {exc}')
        raise SystemExit(1)
