"""Use the configured model and real Windows tools in protected, isolated state."""
import json
import argparse
import os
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
from platform_api.platform import Platform


def wait(check, timeout=160):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            value = check()
            if value:
                return value
        except httpx.TransportError:
            pass
        time.sleep(.5)
    raise AssertionError('Verification condition timed out')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--only-continuous", action="store_true")
    args = parser.parse_args()
    folder = ROOT / 'artifacts' / ('native-agent-' + uuid.uuid4().hex[:10])
    folder.mkdir()
    account = os.environ['USERDOMAIN'] + '\\' + os.environ['USERNAME']
    subprocess.run(['icacls', str(folder), '/inheritance:r', '/grant:r', account + ':(OI)(CI)F', '*S-1-5-18:(OI)(CI)F'], check=True, capture_output=True)
    source = Platform(Settings(data_dir=ROOT / 'data', allow_loopback_http=True))
    live = source.settings()
    assert live['model_base_url'] and live['model_name'], 'A configured model is required'
    app = create_app(Settings(data_dir=folder / 'central', allow_loopback_http=True))
    copied = dict(live)
    if copied['model_key_encrypted']:
        copied['model_key_encrypted'] = app.state.platform.secrets.encrypt(source.secrets.decrypt(copied['model_key_encrypted']))
    app.state.platform.store.put('settings', 'main', copied)
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0)); port = reservation.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error', access_log=False))
    thread = threading.Thread(target=server.run, daemon=True); thread.start()
    worker = None
    report = {'passed': False, 'model': live['model_name'], 'real_model': True, 'real_windows_worker': True, 'isolated_state': True, 'checks': []}
    log = (folder / 'worker.log').open('w', encoding='utf-8')
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', trust_env=False, timeout=15) as web:
            wait(lambda: web.get('/health').status_code == 200)
            web.post('/api/setup', json={'username': 'native_agent_test', 'password': uuid.uuid4().hex + uuid.uuid4().hex}).raise_for_status()
            token = web.post('/api/enrollment-tokens', json={'group_name': 'native-test'}).json()['token']
            config = folder / 'worker.json'
            config.write_text(json.dumps({'CentralUrl': f'http://127.0.0.1:{port}', 'EnrollmentToken': token, 'StateDirectory': str(folder / 'worker-state'), 'AllowLoopbackHttp': True, 'HeartbeatSeconds': 1}), encoding='utf-8')
            binary = ROOT / 'robot/bin/Release/net10.0-windows/ManagedRobot.exe'
            worker = subprocess.Popen([str(binary), '--config', str(config), '--foreground'], stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
            robot = wait(lambda: next(iter(web.get('/api/robots').json()), None))
            alias = robot['profile']['alias']
            assert robot['profile']['revision'] == 0
            assert 'command.run' in robot['capabilities']['tools']
            report['checks'].append('connected_without_profile_configuration')

            def ask(prompt, conversation=None):
                payload = {'target': 'leader', 'message': '@' + alias + ' ' + prompt, 'agent_mode': True}
                if conversation:
                    payload['conversation_id'] = conversation
                result = web.post('/api/chat', json=payload); result.raise_for_status(); initial = result.json()
                def finished():
                    if worker.poll() is not None:
                        raise AssertionError('Worker exited; inspect its protected robot.log')
                    row = web.get('/api/conversations/' + initial['conversation_id']).json()
                    run = next(r for r in row['runs'] if r['id'] == initial['runs'][0]['id'])
                    if run['status'] in ('FAILED', 'NEEDS_CENTRAL_ACTION', 'CANCELLED'):
                        raise AssertionError('Agent did not complete: ' + run['reply'][:350])
                    return run if run['status'] == 'COMPLETED' else None
                return wait(finished), initial['conversation_id']

            if not args.only_continuous:
                run, _ = ask('当前 CPU 使用情况怎么样？请获取一次真实采样后回答我。')
                assert len([s for s in run['steps'] if s['tool'] == 'cpu.sample']) == 1
                assert '%' in run['reply']
                assert not any(word in run['reply'] for word in ('工具步数', '预算', 'tool_call'))
                report['checks'].append('real_model_cpu_single_sample_and_natural_answer')
                run, _ = ask("请执行 PowerShell 命令 Write-Output 'native-agent-command-ok'，告诉我实际输出。")
                commands = [s for s in run['steps'] if s['tool'] == 'command.run']
                assert commands and commands[0]['data']['exit_code'] == 0
                assert 'native-agent-command-ok' in commands[0]['data']['stdout']
                report['checks'].append('real_model_command_execution')
                workspace = robot['capabilities']['agent_workspace']
                target = str(Path(workspace) / 'native-test.txt')
                run, conversation = ask(f'请使用文件写入能力新建文件 "{target}"，内容为 native-created，完成后告诉我。')
                assert Path(target).read_text(encoding='utf-8').strip() == 'native-created'
                run, _ = ask('请先读取刚才的文件，再使用文件写入能力把内容改成 native-updated。', conversation)
                assert Path(target).read_text(encoding='utf-8').strip() == 'native-updated'
                assert any(s['tool'] == 'file.read' for s in run['steps'])
                assert any(s['tool'] == 'file.write' for s in run['steps'])
                report['checks'].append('real_model_file_creation_and_hash_checked_modification')
            run, _ = ask('请创建持续任务，每5秒采样一次 CPU 并保存监控结果。')
            assert run.get('task_id'), 'Model must create a persistent task from dialogue'
            task_id = run['task_id']
            def sampled():
                rows = web.get('/api/tasks/' + task_id + '/results').json()
                return rows if len(rows) >= 2 else None
            results = wait(sampled)
            assert any(r['data'].get('outcome') == 'success' for r in results)
            web.post('/api/tasks/' + task_id + '/control', json={'action': 'pause'}).raise_for_status()
            web.post('/api/tasks/' + task_id + '/control', json={'action': 'resume'}).raise_for_status()
            web.post('/api/tasks/' + task_id + '/control', json={'action': 'stop'}).raise_for_status()
            report['checks'].append('real_model_generated_continuous_task_and_real_repeated_execution')
            assert web.get('/api/reboots').json() == []
            report['passed'] = True
    except Exception as exc:
        report['failure'] = type(exc).__name__ + ': ' + str(exc)[:500]
        raise
    finally:
        if worker:
            worker.terminate(); worker.wait(timeout=15)
        log.close(); server.should_exit = True; thread.join(timeout=10)
        app.state.platform.agent_hub.pool.shutdown(wait=True)
        (folder / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({'passed': report['passed'], 'checks': report['checks'], 'report': str(folder / 'report.json')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
