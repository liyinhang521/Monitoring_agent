"""Safe real Windows robot integration: isolated stores, read-only tools, no SCM/reboot."""
import argparse
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid

import httpx

ROOT = Path(__file__).resolve().parents[1]


def wait_for(check, timeout=90, description='condition'):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            value = check()
            if value:
                return value
        except httpx.TransportError:
            pass
        time.sleep(1)
    raise AssertionError('Timed out waiting for ' + description)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robot', type=Path, default=ROOT / 'robot/bin/Release/net10.0-windows/ManagedRobot.exe')
    parser.add_argument('--port', type=int, default=8770)
    args = parser.parse_args()
    binary = args.robot.resolve(strict=True)
    run_dir = ROOT / 'artifacts' / ('robot-integration-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:6])
    run_dir.mkdir(parents=True)
    isolated_binary_dir = run_dir / 'worker-binaries'
    shutil.copytree(binary.parent, isolated_binary_dir, ignore=shutil.ignore_patterns('*.db', '*.db-*', 'identity.bin', 'robot.json', '*.log'))
    worker_binary = isolated_binary_dir / binary.name
    inputs = run_dir / 'authorized-inputs'
    inputs.mkdir()
    (inputs / 'reference.txt').write_text('Reference inventory content', encoding='utf-8')
    (inputs / 'sample.log').write_text('INTEGRATION_REFERENCE_LINE\n', encoding='utf-8')
    report = {'started_at': datetime.now(timezone.utc).isoformat(), 'robot_binary': str(binary), 'binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest(), 'checks': [], 'real_reboot_executed': False, 'windows_service_installed': False}
    def checked(name, evidence):
        report['checks'].append({'name': name, 'passed': True, 'evidence': evidence})
        print('PASS ' + name, flush=True)
    server_log = (run_dir / 'server.log').open('w', encoding='utf-8')
    worker_log = (run_dir / 'process.log').open('w', encoding='utf-8')
    server = None
    worker = None
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        # Refuse to interact with an existing process or accidentally use somebody else's store.
        with httpx.Client(timeout=2, trust_env=False) as probe:
            try:
                probe.get(f'http://127.0.0.1:{args.port}/health')
            except httpx.TransportError:
                pass
            else:
                raise AssertionError('Integration port already occupied; select a free port')
        server = subprocess.Popen([sys.executable, str(ROOT / 'scripts/run_server.py'), '--dev', '--port', str(args.port), '--data-dir', str(run_dir / 'central-state')], cwd=ROOT, stdout=server_log, stderr=server_log, creationflags=flags)
        with httpx.Client(base_url=f'http://127.0.0.1:{args.port}', timeout=10, trust_env=False) as web:
            wait_for(lambda: web.get('/health').status_code == 200, description='isolated central startup')
            response = web.post('/api/setup', json={'username': 'integration_admin', 'password': uuid.uuid4().hex + uuid.uuid4().hex})
            response.raise_for_status()
            enrollment = web.post('/api/enrollment-tokens', json={'group_name': 'safe-integration'}).json()['token']
            config_path = run_dir / 'robot.json'
            config_path.write_text(json.dumps({'CentralUrl': f'http://127.0.0.1:{args.port}', 'EnrollmentToken': enrollment, 'StateDirectory': str(run_dir / 'robot-state'), 'AllowLoopbackHttp': True, 'HeartbeatSeconds': 2, 'MaxConcurrency': 3, 'Name': 'Safe real integration robot'}), encoding='utf-8')
            def launch():
                return subprocess.Popen([str(worker_binary), '--config', str(config_path), '--foreground'], cwd=isolated_binary_dir, stdout=worker_log, stderr=worker_log, creationflags=flags)
            worker = launch()
            robots = wait_for(lambda: web.get('/api/robots').json(), description='real robot enrollment')
            assert worker.poll() is None, 'Real robot exited during startup; inspect protected state log'
            robot_id = robots[0]['id']
            checked('real_device_enrollment', {'robot_id': robot_id, 'agent_version': robots[0]['agent_version']})
            tasks = []
            for template, tool in [('cpu', 'cpu.sample'), ('process', 'process.list'), ('service', 'service.status'), ('file', 'file.inventory'), ('log', 'log.tail')]:
                response = web.post('/api/tasks', json={'title': 'Integration ' + template, 'prompt': 'Read only authorized ' + template + ' data', 'plan_mode': 'template', 'template': template, 'robot_ids': [robot_id], 'allowed_tools': [tool], 'allowed_paths': [str(inputs)] if template in ('file', 'log') else [], 'interval_seconds': 5})
                response.raise_for_status()
                tasks.append(response.json())
            assert all('computer.reboot' not in t['allowed_tools'] for t in tasks)
            triggers = wait_for(lambda: (rows if len(rows := web.get('/api/triggers').json()) == 5 else None), description='five autonomous Trigger registrations')
            checked('autonomous_trigger_registration', {'count': len(triggers), 'revisions': [t['revision'] for t in triggers]})
            def success(task):
                rows = web.get(f"/api/tasks/{task['id']}/results").json()
                return next((r for r in rows if r['data']['outcome'] == 'success'), None)
            results = [wait_for(lambda task=t: success(task), timeout=120, description=t['template'] + ' real result') for t in tasks]
            cpu = results[0]['data']['tool_results'][0]['data']
            assert 0 <= cpu['value'] <= 100 and cpu['unit'] == '%'
            assert 'reference.txt' in json.dumps(results[3]['data'])
            assert 'INTEGRATION_REFERENCE_LINE' in json.dumps(results[4]['data'])
            checked('five_read_only_tools_real_results', {'cpu_value': cpu['value'], 'outcomes': [r['data']['outcome'] for r in results]})
            cpu_task = tasks[0]
            cpu_trigger = next(t for t in triggers if t['task_id'] == cpu_task['id'])
            edited = cpu_trigger['definition'] | {'interval_seconds': 10}
            response = web.put(f"/api/triggers/{cpu_trigger['id']}", json={'base_revision': cpu_trigger['revision'], 'definition': edited})
            response.raise_for_status()
            def revised():
                row = next(t for t in web.get('/api/triggers').json() if t['id'] == cpu_trigger['id'])
                return row if row['revision'] == 2 and row['reported_state'] == 'ENABLED' else None
            wait_for(revised, description='signed revised Trigger activation')
            checked('signed_trigger_revision_update', {'revision': 2})
            web.post(f"/api/tasks/{cpu_task['id']}/control", json={'action': 'pause'}).raise_for_status()
            wait_for(lambda: next(t for t in web.get('/api/triggers').json() if t['id'] == cpu_trigger['id'])['reported_state'] == 'PAUSED', description='robot pause acknowledgment')
            time.sleep(3)
            count = len(web.get(f"/api/tasks/{cpu_task['id']}/results").json())
            time.sleep(7)
            assert count == len(web.get(f"/api/tasks/{cpu_task['id']}/results").json())
            checked('pause_stops_new_occurrences', {'result_count': count})
            worker.terminate()
            worker.wait(timeout=20)
            worker = launch()
            wait_for(lambda: worker.poll() is None and next(t for t in web.get('/api/triggers').json() if t['id'] == cpu_trigger['id'])['reported_state'] == 'PAUSED', description='restart preserves paused Trigger')
            time.sleep(5)
            assert len(web.get('/api/robots').json()) == 1
            assert len(web.get('/api/triggers').json()) == 5
            assert count == len(web.get(f"/api/tasks/{cpu_task['id']}/results").json())
            checked('process_restart_preserves_identity_and_pause', {'robots': 1, 'triggers': 5})
            web.post(f"/api/tasks/{cpu_task['id']}/control", json={'action': 'resume'}).raise_for_status()
            wait_for(lambda: len(web.get(f"/api/tasks/{cpu_task['id']}/results").json()) > count, description='resume real results')
            checked('resume_restores_execution', {})
            for t in tasks:
                web.post(f"/api/tasks/{t['id']}/control", json={'action': 'stop'}).raise_for_status()
            wait_for(lambda: all(t['reported_state'] == 'DISABLED' for t in web.get('/api/triggers').json()), description='all stopped acknowledgments')
            worker.terminate()
            worker.wait(timeout=20)
            worker = launch()
            time.sleep(7)
            assert len(web.get('/api/triggers').json()) == 5
            assert all(t['desired_state'] == 'DISABLED' and t['reported_state'] == 'DISABLED' for t in web.get('/api/triggers').json())
            occurrences = [r['occurrence_id'] for t in tasks for r in web.get(f"/api/tasks/{t['id']}/results").json()]
            assert len(occurrences) == len(set(occurrences))
            checked('stop_survives_restart_and_occurrences_unique', {'occurrences': len(occurrences)})
            assert web.get('/api/reboots').json() == [], 'Integration must never authorize reboot'
            report['passed'] = True
    except Exception as exc:
        report['passed'] = False
        report['failure'] = type(exc).__name__ + ': ' + str(exc)
        print('FAIL ' + report['failure'], flush=True)
    finally:
        for process in (worker, server):
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        server_log.close()
        worker_log.close()
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        (run_dir / 'validation.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        print('Evidence: ' + str(run_dir / 'validation.json'), flush=True)
    return 0 if report.get('passed') else 1


if __name__ == '__main__':
    raise SystemExit(main())
