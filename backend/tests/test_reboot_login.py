import base64
import hashlib
import json
from datetime import timedelta

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from test_platform import env
from platform_api.reboot_commands import parse_reboot_message
from platform_api.store import utcnow


@pytest.mark.parametrize('message', ['现在要求你重启电脑', '我需要你重启电脑并进入桌面', '请重启这台电脑，然后自动登录进入桌面', '重启你的电脑，并进入桌面', '请重启你自己的电脑，然后进入桌面', '重启当前电脑并进入桌面', '重启你的电脑'])
def test_long_imperative_is_a_command(message):
    command = parse_reboot_message(message)
    assert command is not None
    assert command['force_apps_closed'] is False
    assert command['auto_login_once'] == ('桌面' in message)


@pytest.mark.parametrize('message', ['不要重启电脑并进入桌面', '如果失败就重启电脑', '你能重启电脑并进入桌面吗？', '示例：“重启电脑并进入桌面”', '重启电脑并删除文件', '不要重启你的电脑', '如果失败就重启你的电脑', '重启你的电脑并删除文件', '你能重启你的电脑吗？'])
def test_unsafe_or_ambiguous_text_is_not_a_command(message):
    assert parse_reboot_message(message) is None


def make_login(web, robot):
    response = web.post('/api/chat', json={'agent_mode': True, 'target': robot['robot_id'], 'message': '现在要求你重启电脑并进入桌面', 'request_id': 'once-login'})
    assert response.status_code == 200, response.text
    return response.json()['runs'][0]['command']


def enable(app, robot, **extra):
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities'].update(auto_login_once_supported=True, reboot_unattended_supported=True, **extra)
    app.state.platform.store.put('robots', row['id'], row)


def test_screenshot_request_uses_signed_flow_and_explains_login_policy(env):
    web, robot, headers, app = env
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities'].update(reboot_available=True, reboot_unattended_supported=False,
                               auto_login_once_supported=False,
                               auto_login_reason='LOGIN_POLICY_BLOCKED: 电脑启用了登录告示，Windows 自动登录会受阻')
    app.state.platform.store.put('robots', row['id'], row)
    body = {'agent_mode': True, 'target': 'leader', 'message': '@test 重启你的电脑，并进入桌面',
            'request_id': 'screenshot-desktop-once'}
    response = web.post('/api/chat', json=body)
    assert response.status_code == 200, response.text
    run = response.json()['runs'][0]
    assert run['model_used'] is False
    assert run['command']['status'] == 'AWAITING_CONFIGURATION'
    assert run['command']['auto_login_once'] is True
    assert run['command']['force_apps_closed'] is False
    assert '**尚未执行重启**' in run['reply']
    assert '登录告示' in run['reply']
    assert '电脑管理员' in run['reply']
    assert '未提供专用重启能力' not in run['reply']
    repeat = web.post('/api/chat', json=body).json()['runs'][0]
    assert repeat['command']['operation_id'] == run['command']['operation_id']
    assert len(app.state.platform.store.all('reboots')) == 1
    assert app.state.platform.store.all('reboot_secrets') == []
    heartbeat = web.post('/agent/heartbeat', headers=headers,
                         json={'boot_id': 'before', 'service_instance_id': 'test'}).json()
    assert json.loads(base64.b64decode(heartbeat['payload']))['commands'] == []


def test_desktop_command_waits_for_secure_configuration_and_redacts_chat(env):
    web, robot, headers, app = env
    response = web.post('/api/chat', json={'agent_mode': True, 'target': robot['robot_id'], 'message': '我的Windows登录密码是 SYNTHETIC-NEVER-LOG，现在要求你重启电脑并进入桌面'})
    assert response.status_code == 200, response.text
    command = response.json()['runs'][0]['command']
    assert command['status'] == 'AWAITING_CONFIGURATION'
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'test'}).json()
    assert json.loads(base64.b64decode(heartbeat['payload']))['commands'] == []
    for kind in ('conversations', 'agent_runs', 'tasks', 'reboots', 'events', 'audits'):
        assert 'SYNTHETIC-NEVER-LOG' not in json.dumps(app.state.platform.store.all(kind))


def test_credentials_are_encrypted_device_scoped_and_erased_after_claim(env):
    web, robot, headers, app = env
    enable(app, robot)
    command = make_login(web, robot)
    path = f"/api/reboots/{command['operation_id']}/login"
    response = web.post(path, json={'username': 'test-user', 'domain': '.', 'password': 'SYNTHETIC-ONLY-PASSWORD', 'force_apps_closed': False})
    assert response.status_code == 200, response.text
    assert response.json()['status'] == 'PREPARING'
    assert 'SYNTHETIC-ONLY-PASSWORD' not in web.get('/api/reboots').text
    secret = app.state.platform.store.all('reboot_secrets')[0]
    assert 'SYNTHETIC-ONLY-PASSWORD' not in json.dumps(secret)
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'test'}).json()
    assert 'SYNTHETIC-ONLY-PASSWORD' not in base64.b64decode(heartbeat['payload']).decode()
    claim_path = f"/agent/reboots/{command['operation_id']}/login-secret"
    assert web.post(claim_path, json={}).status_code == 401
    envelope = web.post(claim_path, headers=headers, json={})
    assert envelope.status_code == 200, envelope.text
    raw = base64.b64decode(envelope.json()['ciphertext'])
    key = hashlib.sha256((robot['device_token'] + ':reboot-login-v1').encode()).digest()
    plain = AESGCM(key).decrypt(raw[:12], raw[12:], command['operation_id'].encode())
    assert json.loads(plain)['password'] == 'SYNTHETIC-ONLY-PASSWORD'
    assert app.state.platform.store.all('reboot_secrets') == []
    assert web.post(claim_path, headers=headers, json={}).status_code == 409


def test_policy_block_and_nonforce_gate_do_not_arm_reboot(env):
    web, robot, headers, app = env
    command = make_login(web, robot)
    path = f"/api/reboots/{command['operation_id']}/login"
    response = web.post(path, json={'username': 'test-user', 'password': 'SYNTHETIC-ONLY', 'force_apps_closed': False})
    assert response.status_code == 409
    enable(app, robot)
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities']['reboot_unattended_supported'] = False
    app.state.platform.store.put('robots', row['id'], row)
    assert web.post(path, json={'username': 'test-user', 'password': 'SYNTHETIC-ONLY', 'force_apps_closed': False}).status_code == 409
    assert app.state.platform.store.all('reboot_secrets') == []


def test_new_boot_alone_cannot_claim_desktop_success(env):
    web, robot, headers, app = env
    enable(app, robot)
    command = make_login(web, robot)
    op = app.state.platform.store.get('reboots', command['operation_id'])
    op.update(status='SUBMITTED', original_boot_id='before')
    app.state.platform.store.put('reboots', op['operation_id'], op)
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'after', 'service_instance_id': 'test2', 'capabilities': {'boot_evidence_verified': True}})
    assert web.get('/api/reboots').json()[0]['status'] == 'VERIFYING_LOGIN'
    event = {'event_id': 'premature-success', 'type': 'reboot_state', 'data': {'operation_id': op['operation_id'], 'device_control_seq': op['device_control_seq'], 'status': 'VERIFIED'}}
    assert web.post('/agent/events', headers=headers, json=event).status_code == 400
    event['event_id'] = 'desktop-success'
    event['data'].update(desktop_verified=True, login_cleanup='CLEARED')
    assert web.post('/agent/events', headers=headers, json=event).status_code == 200
    assert web.get('/api/reboots').json()[0]['status'] == 'VERIFIED'


def test_password_validation_never_echoes_input(env):
    web, robot, headers, app = env
    command = make_login(web, robot)
    response = web.post(f"/api/reboots/{command['operation_id']}/login", json={'username': '', 'password': 'SYNTHETIC-PRIVATE'})
    assert response.status_code == 422
    assert 'SYNTHETIC-PRIVATE' not in response.text


def test_expiration_erases_unused_credentials_even_without_robot_heartbeat(env):
    web, robot, headers, app = env
    enable(app, robot)
    command = make_login(web, robot)
    assert web.post(f"/api/reboots/{command['operation_id']}/login", json={'username': 'test-user', 'password': 'SYNTHETIC-ONLY'}).status_code == 200
    app.state.platform.operations.sweep(utcnow() + timedelta(minutes=6))
    assert app.state.platform.store.all('reboot_secrets') == []
    assert web.get('/api/reboots').json()[0]['status'] == 'EXPIRED'


def test_cleanup_failure_remains_alerted_until_robot_reports_clear(env):
    web, robot, headers, app = env
    command = make_login(web, robot)
    op = app.state.platform.store.get('reboots', command['operation_id'])
    op.update(status='FAILED', login_cleanup='FAILED', error='Synthetic cleanup failure')
    app.state.platform.store.put('reboots', op['operation_id'], op)
    app.state.platform.operations.sweep()
    alert = next(a for a in web.get('/api/alerts').json() if a.get('type') == 'login_cleanup')
    assert alert['status'] == 'OPEN'
    event = {'event_id': 'cleanup-retry-success', 'type': 'reboot_state', 'data': {'operation_id': op['operation_id'], 'device_control_seq': op['device_control_seq'], 'status': 'FAILED', 'login_cleanup': 'CLEARED'}}
    assert web.post('/agent/events', headers=headers, json=event).status_code == 200
    app.state.platform.operations.sweep()
    assert next(a for a in web.get('/api/alerts').json() if a['id'] == alert['id'])['status'] == 'RESOLVED'


def test_cancel_configuration_wait_is_idempotent_and_removes_secrets(env):
    web, robot, headers, app = env
    command = make_login(web, robot)
    path = f"/api/reboots/{command['operation_id']}/cancel"
    assert web.post(path, json={}).json()['status'] == 'CANCELLED'
    assert web.post(path, json={}).json()['status'] == 'CANCELLED'
    assert app.state.platform.store.all('reboot_secrets') == []


def test_direct_command_task_also_waits_before_desktop_reboot(env):
    web, robot, headers, app = env
    response = web.post('/api/tasks', json={'title': 'Synthetic desktop command', 'prompt': '重启电脑并进入桌面', 'robot_ids': [robot['robot_id']], 'allowed_tools': ['computer.reboot']})
    assert response.status_code == 200, response.text
    assert response.json()['operations'][0]['status'] == 'AWAITING_CONFIGURATION'
    assert response.json()['operations'][0]['auto_login_once'] is True


def test_all_creates_distinct_operations_and_secrets_are_device_scoped(env):
    web, robot, headers, app = env
    code = web.post('/api/enrollment-tokens', json={'group_name': 'pilot'}).json()['token']
    other = web.post('/agent/enroll', json={'enrollment_token': code, 'name': 'Other robot', 'hostname': 'OTHER', 'os_version': 'Windows test', 'agent_version': '0.4.2', 'capabilities': {}}).json()
    response = web.post('/api/chat', json={'target': 'all', 'agent_mode': True, 'message': '重启电脑并进入桌面'})
    assert response.status_code == 200, response.text
    commands = [r['command'] for r in response.json()['runs']]
    assert len({c['operation_id'] for c in commands}) == 2
    assert all(c['status'] == 'AWAITING_CONFIGURATION' for c in commands)
    own = next(r['command'] for r in response.json()['runs'] if r['robot_id'] == robot['robot_id'])
    enable(app, robot)
    assert web.post(f"/api/reboots/{own['operation_id']}/login", json={'username': 'test-user', 'password': 'SYNTHETIC-ONLY'}).status_code == 200
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'test'})
    wrong = web.post(f"/agent/reboots/{own['operation_id']}/login-secret", headers={'Authorization': f"Bearer {other['device_token']}"}, json={})
    assert wrong.status_code == 404
    assert len(app.state.platform.store.all('reboot_secrets')) == 1
