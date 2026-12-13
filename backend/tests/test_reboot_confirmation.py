import base64
import json
from datetime import timedelta
import pytest
from test_platform import env
from platform_api.reboot_commands import parse_reboot_message
from platform_api.store import utcnow

@pytest.mark.parametrize('message,force', [
    ('使用computer.reboot工具重启电脑', False),
    ('使用 computer.reboot 工具强制重启电脑', True),
    ('执行powershell指令：Restart-Computer -Force', True),
    ('Restart-Computer -Force', True),
    ('执行 PowerShell 命令：Restart-Computer', False),
])
def test_explicit_reboot_spellings_use_independent_flow(message, force):
    assert parse_reboot_message(message) == {'force_apps_closed': force, 'auto_login_once': False}

@pytest.mark.parametrize('message', ['Restart-Computer -Force; Remove-Item a', 'Restart-Computer -ComputerName other', 'Restart-Computer -WhatIf', '不要执行powershell指令：Restart-Computer -Force'])
def test_arbitrary_scripts_are_not_reboot_authorization(message):
    assert parse_reboot_message(message) is None

def pending(env):
    web, robot, headers, app = env
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities'].update(reboot_available=True, reboot_unattended_supported=False, reboot_force_supported=True)
    app.state.platform.store.put('robots', row['id'], row)
    response = web.post('/api/chat', json={'agent_mode': True, 'target': robot['robot_id'], 'message': '重启电脑'})
    assert response.status_code == 200, response.text
    return response.json()['runs'][0]

def commands(web, headers):
    envelope = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'fixture', 'capabilities': {'reboot_available': True, 'reboot_unattended_supported': False, 'reboot_force_supported': True}}).json()
    return json.loads(base64.b64decode(envelope['payload']))['commands']

def test_nonforce_request_waits_for_explicit_central_confirmation(env):
    web, robot, headers, app = env
    run = pending(env)
    assert run['command']['status'] == 'AWAITING_CONFIRMATION'
    assert '确认' in run['reply'] and '未保存' in run['reply']
    assert commands(web, headers) == []
    path = '/api/reboots/' + run['command']['operation_id'] + '/confirm'
    assert web.post(path, json={'force_apps_closed': False}).status_code == 422
    assert web.post(path, json={'force_apps_closed': 'true'}).status_code == 422
    confirmed = web.post(path, json={'force_apps_closed': True})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()['status'] == 'PREPARING'
    assert confirmed.json()['force_apps_closed'] is True
    repeat = web.post(path, json={'force_apps_closed': True})
    assert repeat.status_code == 200
    assert repeat.json()['operation_id'] == confirmed.json()['operation_id']
    issued = commands(web, headers)
    assert len(issued) == 1 and issued[0]['force_apps_closed'] is True and issued[0]['max_attempts'] == 1

def test_confirmation_rechecks_expiration_and_cancellation(env):
    web, robot, headers, app = env
    run = pending(env)
    id = run['command']['operation_id']
    op = app.state.platform.store.get('reboots', id)
    op['expires_at'] = (utcnow() - timedelta(seconds=1)).isoformat()
    app.state.platform.store.put('reboots', id, op)
    assert web.post(f'/api/reboots/{id}/confirm', json={'force_apps_closed': True}).status_code == 409
    app.state.platform.operations.sweep()
    assert app.state.platform.store.get('reboots', id)['status'] == 'EXPIRED'
    run = pending(env)
    id = run['command']['operation_id']
    assert web.post(f'/api/reboots/{id}/cancel', json={}).status_code == 200
    assert web.post(f'/api/reboots/{id}/confirm', json={'force_apps_closed': True}).status_code == 409
    assert commands(web, headers) == []

def test_confirmation_rechecks_actor_role_and_device_capability(env):
    web, robot, headers, app = env
    run = pending(env)
    path = '/api/reboots/' + run['command']['operation_id'] + '/confirm'
    user = app.state.platform.store.all('users')[0]
    user['role'] = 'owner'
    app.state.platform.store.put('users', user['id'], user)
    assert web.post(path, json={'force_apps_closed': True}).status_code == 403
    user['role'] = 'admin'
    app.state.platform.store.put('users', user['id'], user)
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities']['reboot_force_supported'] = False
    app.state.platform.store.put('robots', row['id'], row)
    assert web.post(path, json={'force_apps_closed': True}).status_code == 409
    assert commands(web, headers) == []


def test_pending_confirmation_cannot_be_advanced_by_device_report(env):
    web, robot, headers, app = env
    run = pending(env)
    op = app.state.platform.store.get('reboots', run['command']['operation_id'])
    response = web.post('/agent/events', headers=headers, json={'event_id': 'unsolicited', 'type': 'reboot_state', 'data': {'operation_id': op['operation_id'], 'device_control_seq': op['device_control_seq'], 'status': 'SUBMITTED'}})
    assert response.status_code == 409, response.text
    assert app.state.platform.store.get('reboots', op['operation_id'])['status'] == 'AWAITING_CONFIRMATION'
