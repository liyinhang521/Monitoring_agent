"""Read-only local deployment checks. Does not submit tasks, emails or reboots."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import subprocess
import httpx

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / 'artifacts/platform-0.5.0'


def main():
    baseline = json.loads((FOLDER / 'baseline.json').read_text(encoding='utf-8'))
    with httpx.Client(base_url='http://127.0.0.1:8765', trust_env=False, timeout=15) as web:
        health = web.get('/health').json()
        assets_match = all(web.get('/assets/' + path.name).content == path.read_bytes() for path in (ROOT / 'frontend/dist/assets').iterdir() if path.is_file())
    with sqlite3.connect(f'file:{(ROOT / "data/platform.db").as_posix()}?mode=ro', uri=True) as db:
        rows = db.execute('SELECT kind,id,body FROM records').fetchall()
    groups = {kind: {id: body for k, id, body in rows if k == kind} for kind in {row[0] for row in rows}}
    retained = {kind: all(id in groups.get(kind, {}) and hashlib.sha256(groups[kind][id].encode()).hexdigest() == expected for id, expected in entries.items()) for kind, entries in baseline['state_hashes'].items()}
    history = {kind: set(ids) <= groups.get(kind, {}).keys() for kind, ids in baseline['ids'].items()}
    old_robot = baseline['robots'][0]
    robot = json.loads(groups['robots'][old_robot['id']])
    command = "[PSCustomObject]@{boot=(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o');service=(Get-CimInstance Win32_Service -Filter \"Name='MultiAgentRobot-office01'\" | Select-Object Name,State,StartMode,StartName,ProcessId)} | ConvertTo-Json -Depth 4 -Compress"
    host = json.loads(subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', command], capture_output=True, text=True, check=True).stdout)
    before = (FOLDER / 'boot-before.txt').read_text(encoding='utf-8-sig').strip()
    update = json.loads((ROOT / 'artifacts/robot-update-office01-0.5.0.json').read_text(encoding='utf-8-sig'))
    deployment = json.loads((ROOT / 'artifacts/local-platform-0.5.0-deployment.json').read_text(encoding='utf-8-sig'))
    capabilities = robot.get('capabilities', {})
    checks = {
        'central_0_5_0_healthy': health == {'ok': True, 'version': '0.5.0'},
        'served_assets_match_final_build': assets_match,
        'robot_0_5_0_heartbeat': robot['agent_version'] == '0.5.0' and capabilities.get('agent_version') == '0.5.0' and (datetime.now(timezone.utc) - datetime.fromisoformat(robot['last_seen'])).total_seconds() < 30,
        'windows_os_adapter_reported': capabilities.get('os_family') == 'windows' and capabilities.get('command_shell') == 'powershell' and capabilities.get('service_manager') == 'scm',
        'robot_id_and_display_name_retained': robot['id'] == old_robot['id'] and robot['name'] == old_robot['name'],
        'service_running_automatic_system': host['service']['State'] == 'Running' and host['service']['StartMode'] == 'Auto' and host['service']['StartName'] == 'LocalSystem',
        'installer_retained_identity_config_state': update.get('passed') and update.get('identity_retained') and update.get('configuration_retained') and update.get('state_files_retained'),
        'central_deployment_state_retained': deployment.get('passed') is True,
        'settings_users_profiles_retained': all(retained.values()),
        'task_conversation_history_retained': all(history.values()),
        'no_reboot_operation_created': set(baseline['ids']['reboots']) == groups.get('reboots', {}).keys(),
        'system_boot_time_unchanged': before == host['boot'],
        'robot_boot_id_unchanged': old_robot['boot_id'] == robot.get('boot_id'),
    }
    for name in ['Platform-0.5.0.zip', 'Robot-0.5.0-win-x64.zip', 'Robot-0.5.0-linux-x64.tar.gz']:
        package = ROOT / 'releases' / name
        report = json.loads(Path(str(package) + '.build.json').read_text(encoding='utf-8-sig'))
        checks['package_' + name + '_hash_matches_build'] = hashlib.sha256(package.read_bytes()).hexdigest() == report['sha256']
    report = {'passed': all(checks.values()), 'version': '0.5.0', 'checks': checks, 'counts_before': baseline['counts'], 'counts_after': {kind: len(groups.get(kind, {})) for kind in baseline['counts']}, 'robot': {key: robot.get(key) for key in ('id', 'name', 'hostname', 'agent_version', 'last_seen')}, 'linux_native_deployment_verified': False, 'actual_computer_reboot_performed': False}
    (FOLDER / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
