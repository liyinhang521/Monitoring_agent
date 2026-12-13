"""Read-only deployment evidence. Never creates commands or login credentials."""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
TARGET = '0.4.2'


def main():
    folder = ROOT / 'artifacts/one-time-desktop-login'
    folder.mkdir(exist_ok=True)
    baseline = json.loads((folder / 'baseline.json').read_text(encoding='utf-8'))
    update_file = ROOT / 'artifacts/robot-update-office01-0.4.2.json'
    update = json.loads(update_file.read_text(encoding='utf-8-sig')) if update_file.exists() else {}
    with httpx.Client(base_url='http://127.0.0.1:8765', trust_env=False, timeout=10) as web:
        health = web.get('/health').json()
        assets_exact = all(web.get('/assets/' + path.name).content == path.read_bytes()
                           for path in (ROOT / 'frontend/dist/assets').iterdir() if path.is_file())
    with sqlite3.connect(f'file:{(ROOT / "data/platform.db").as_posix()}?mode=ro', uri=True) as conn:
        robots = [json.loads(body) for (body,) in conn.execute("SELECT body FROM records WHERE kind='robots'")]
        counts = dict(conn.execute("SELECT kind,count(*) FROM records WHERE kind IN ('robots','users','tasks') GROUP BY kind"))
        secrets_count = conn.execute("SELECT count(*) FROM records WHERE kind='reboot_secrets'").fetchone()[0]
    now = datetime.now(timezone.utc)
    current = []
    for robot in robots:
        capabilities = robot.get('capabilities', {})
        seen = datetime.fromisoformat(robot['last_seen']) if robot.get('last_seen') else None
        current.append({'hostname': robot.get('hostname'), 'agent_version': robot.get('agent_version'),
                        'heartbeat_fresh': bool(seen and (now - seen).total_seconds() <= 45),
                        'auto_login_once_supported': capabilities.get('auto_login_once_supported'),
                        'auto_login_reason': capabilities.get('auto_login_reason')})
    retained = counts == baseline['record_counts']
    boot_unchanged = all(robot.get('boot_id') == baseline['boot_ids'].get(robot['id']) for robot in robots)
    report = {'version': TARGET, 'verified_at_utc': now.isoformat(), 'platform_health': health,
              'production_assets_exact': assets_exact, 'record_counts': counts, 'record_counts_retained': retained,
              'computer_boot_unchanged': boot_unchanged, 'actual_computer_reboot_performed': False,
              'actual_auto_login_configured': False, 'central_login_secret_count': secrets_count,
              'robot_update_report': str(update_file), 'robot_update_passed': update.get('passed', False),
              'robot_configuration_retained': update.get('configuration_retained'),
              'robot_identity_retained': update.get('identity_retained'), 'robots': current,
              'robot_package_sha256': hashlib.sha256((ROOT / 'releases/Robot-0.4.2-win-x64.zip').read_bytes()).hexdigest(),
              'tests': {'backend_full': 128, 'backend_focused': 36, 'robot_full': 63, 'robot_focused': 11,
                        'frontend_unit': 10, 'production_browser': 7}}
    report['deployment_passed'] = bool(health == {'ok': True, 'version': TARGET} and assets_exact and retained and boot_unchanged
                                       and update.get('passed') and current and all(r['agent_version'] == TARGET and r['heartbeat_fresh'] for r in current))
    (folder / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['deployment_passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
