"""Exercise two real Windows workers through the new agent loop in isolated state.

The model adapter is deterministic test code. OS tools, HTTP, signatures, worker
state, routing, and multi-step feedback are real; no reboot or SCM installation.
"""
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import uuid

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from platform_api.app import create_app
from platform_api.config import Settings


def wait(check, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            result = check()
            if result:
                return result
        except httpx.TransportError:
            pass
        time.sleep(.5)
    raise AssertionError('Integration condition timed out')


class TestModel:
    def gateway(self, messages, structured=True):
        feedback = [json.loads(m['content']) for m in messages if m['role'] == 'tool']
        if not feedback:
            answer = {'action': 'tool', 'tool': 'cpu.sample', 'parameters': {'window_seconds': 1}, 'reply': '采样当前 CPU'}
        elif len(feedback) == 1:
            assert feedback[0]['outcome'] == 'success'
            answer = {'action': 'tool', 'tool': 'process.list', 'parameters': {'limit': 10}, 'reply': '检查当前进程'}
        else:
            assert all(s['outcome'] == 'success' for s in feedback)
            value = feedback[0]['data']['value']
            answer = {'action': 'final', 'reply': f'CPU 使用率 {value:.2f}%，已读取进程统计。'}
        return json.dumps(answer, ensure_ascii=False)


def main():
    run_dir = ROOT / 'artifacts' / ('agent-workspace-' + uuid.uuid4().hex[:10])
    run_dir.mkdir(parents=True)
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0)); port = reservation.getsockname()[1]
    app = create_app(Settings(data_dir=run_dir / 'central-state', allow_loopback_http=True))
    app.state.platform.agent_hub.planner = lambda: TestModel()
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error'))
    thread = threading.Thread(target=server.run, daemon=True); thread.start()
    workers, logs = [], []
    report = {'model_adapter': 'deterministic test double', 'real_windows_tools': True, 'real_workers': 2, 'same_windows_host': True, 'service_installed': False, 'reboot_executed': False, 'checks': [], 'passed': False}
    try:
        binary = ROOT / 'robot/bin/Debug/net10.0-windows/ManagedRobot.exe'
        assert binary.exists(), 'Build the robot before this check'
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=10) as web:
            wait(lambda: web.get('/health').status_code == 200)
            web.post('/api/setup', json={'username': 'agent_test', 'password': uuid.uuid4().hex + uuid.uuid4().hex}).raise_for_status()
            web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test-double', 'central_instruction': '仅在授权范围内处理任务'}).raise_for_status()
            for index in range(2):
                token = web.post('/api/enrollment-tokens', json={'group_name': 'agent-workspace-test'}).json()['token']
                config = run_dir / f'robot-{index}.json'
                config.write_text(json.dumps({'CentralUrl': f'http://127.0.0.1:{port}', 'EnrollmentToken': token, 'StateDirectory': str(run_dir / f'robot-state-{index}'), 'AllowLoopbackHttp': True, 'HeartbeatSeconds': 1, 'MaxConcurrency': 2, 'Name': f'Real agent worker {index}'}), encoding='utf-8')
                log = (run_dir / f'worker-{index}.log').open('w'); logs.append(log)
                workers.append(subprocess.Popen([str(binary), '--config', str(config), '--foreground'], cwd=binary.parent, stdout=log, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)))
            robots = wait(lambda: (rows if len(rows := web.get('/api/robots').json()) == 2 else None))
            for index, robot in enumerate(robots):
                assert robot['capabilities']['agent_loop_supported']
                web.put(f"/api/robots/{robot['id']}/profile", json={'alias': f'worker{index}', 'role': '真实只读工具测试'}).raise_for_status()
            response = web.post('/api/chat', json={'target': 'leader', 'message': '@All 检查 CPU 和进程', 'agent_mode': True, 'request_id': 'real-all-test'})
            response.raise_for_status(); reply = response.json()
            assert len(reply['runs']) == 2
            def completed():
                row = web.get('/api/conversations/' + reply['conversation_id']).json()
                return row if all(r['status'] == 'COMPLETED' for r in row['runs']) else None
            conversation = wait(completed, timeout=90)
            assert {r['robot_id'] for r in conversation['runs']} == {r['id'] for r in robots}
            for run in conversation['runs']:
                assert [s['tool'] for s in run['steps']] == ['cpu.sample', 'process.list']
                assert all(s['status'] == 'SUCCESS' for s in run['steps'])
                assert 0 <= run['steps'][0]['data']['value'] <= 100
                assert run['steps'][1]['data']['processes']
            report['checks'] += ['two_real_workers_enrolled', 'all_snapshot_routes_two_workers', 'signed_commands_claimed', 'real_cpu_and_process_tools', 'two_step_feedback_and_completion']
            again = web.post('/api/chat', json={'target': 'leader', 'message': '@All 检查 CPU 和进程', 'agent_mode': True, 'request_id': 'real-all-test', 'conversation_id': reply['conversation_id']}).json()
            assert {r['id'] for r in again['runs']} == {r['id'] for r in reply['runs']}
            report['checks'].append('same_request_does_not_duplicate_runs')
            assert web.get('/api/reboots').json() == []
            report['passed'] = True
    except Exception as exc:
        report['failure'] = type(exc).__name__ + ': ' + str(exc)[:500]
        raise
    finally:
        for worker in workers:
            if worker.poll() is None: worker.terminate()
            worker.wait(timeout=15)
        for log in logs: log.close()
        server.should_exit = True; thread.join(timeout=10)
        app.state.platform.agent_hub.pool.shutdown(wait=True)
        (run_dir / 'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        print(json.dumps({'passed': report['passed'], 'checks': report['checks'], 'report': str(run_dir / 'report.json')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
