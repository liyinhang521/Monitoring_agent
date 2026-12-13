import base64
import json
import pytest

from test_platform import env


def enable_force(app, robot):
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities']['reboot_force_supported'] = True
    app.state.platform.store.put('robots', row['id'], row)


def test_explicit_force_command_creates_card_and_signed_one_attempt(env):
    web, robot, headers, app = env
    enable_force(app, robot)
    body = {'reason': 'Explicit synthetic force authorization', 'force_apps_closed': True, 'request_id': 'test-force-request'}
    first = web.post(f"/api/robots/{robot['robot_id']}/reboot", json=body)
    assert first.status_code == 200
    op = first.json()
    assert op['force_apps_closed'] is True
    card = next(t for t in web.get('/api/tasks').json() if t['id'] == op['task_id'])
    assert card['plan_mode'] == 'command'
    assert card['interval_seconds'] == 0
    assert card['allowed_tools'] == ['computer.reboot']
    assert web.get('/api/triggers').json() == []
    second = web.post(f"/api/robots/{robot['robot_id']}/reboot", json=body).json()
    assert second['operation_id'] == op['operation_id']
    assert len(web.get('/api/tasks').json()) == 1
    snapshot = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'test'}).json()
    command = json.loads(base64.b64decode(snapshot['payload']))['commands'][0]
    assert command['force_apps_closed'] is True and command['max_attempts'] == 1
    assert command['task_id'] == card['id']


def test_reboot_only_card_bypasses_recurring_model_plan(env):
    web, robot, headers, app = env
    response = web.post('/api/tasks', json={'title': 'One reboot', 'prompt': '你进行重启吧', 'robot_ids': [robot['robot_id']], 'allowed_tools': ['computer.reboot'], 'plan_mode': 'model', 'interval_seconds': 5})
    assert response.status_code == 200
    card = response.json()
    assert card['plan_mode'] == 'command'
    assert card['interval_seconds'] == 0
    assert len(web.get('/api/reboots').json()) == 1
    assignment = card['assignments'][0]
    assert web.post('/agent/plan', headers=headers, json={'assignment_id': assignment['id']}).status_code == 409
    assert app.state.platform.planner is None


def test_chat_command_creates_card_without_claiming_reboot_completed(env):
    web, robot, headers, app = env
    enable_force(app, robot)
    body = {'target': robot['robot_id'], 'message': '请强制重启电脑一次', 'request_id': 'chat-command-1'}
    response = web.post('/api/chat', json=body)
    assert response.status_code == 200
    reply = response.json()
    assert reply['command']['type'] == 'computer.reboot'
    assert reply['command']['status'] == 'PREPARING'
    assert reply['command']['force_apps_closed'] is True
    assert reply['model_used'] is False
    assert '已重启' not in reply['reply']
    repeat = web.post('/api/chat', json=body).json()
    assert repeat['command']['task_id'] == reply['command']['task_id']
    assert len(web.get('/api/reboots').json()) == 1


@pytest.mark.parametrize('message', ['不要重启电脑', '为什么重启失败？', '你能重启电脑吗？', '查看重启记录', '如果失败就重启电脑'])
def test_chat_questions_negations_and_conditions_do_not_issue_reboot(env, message):
    web, robot, headers, app = env
    assert web.post('/api/chat', json={'target': robot['robot_id'], 'message': message}).status_code == 200
    assert web.get('/api/reboots').json() == []


def test_stopping_undispatched_command_card_cancels_operation(env):
    web, robot, headers, app = env
    op = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'Synthetic cancellation'}).json()
    response = web.post(f"/api/tasks/{op['task_id']}/control", json={'action': 'stop'})
    assert response.status_code == 200
    assert app.state.platform.store.get('reboots', op['operation_id'])['status'] == 'CANCELLED'
    snapshot = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'test'}).json()
    assert json.loads(base64.b64decode(snapshot['payload']))['commands'] == []


def test_verified_new_boot_updates_card_and_single_execution_record(env):
    web, robot, headers, app = env
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'before', 'service_instance_id': 'test'})
    op = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'Synthetic boot verification'}).json()
    for state in ('PREPARING', 'SUBMITTED'):
        event = {'event_id': 'test-state-' + state, 'type': 'reboot_state', 'data': {'operation_id': op['operation_id'], 'device_control_seq': op['device_control_seq'], 'status': state}}
        assert web.post('/agent/events', headers=headers, json=event).status_code == 200
    before = web.get(f"/api/tasks/{op['task_id']}/results").json()
    assert len(before) == 1 and before[0]['data']['outcome'] == 'pending'
    assert before[0]['data']['tool_results'][0]['data']['status'] == 'SUBMITTED'
    assert before[0]['data']['finished_at'] is None
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'after', 'service_instance_id': 'test2', 'capabilities': {'boot_evidence_verified': True}})
    card = next(t for t in web.get('/api/tasks').json() if t['id'] == op['task_id'])
    assert card['status'] == 'COMPLETED'
    results = web.get(f"/api/tasks/{op['task_id']}/results").json()
    assert len(results) == 1 and results[0]['data']['outcome'] == 'success'
    assert results[0]['data']['tool_results'][0]['data']['new_boot_id'] == 'after'


def test_new_human_authorization_is_not_blocked_by_previous_daily_budget(env):
    web, robot, headers, app = env
    first = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'First synthetic command'}).json()
    old = app.state.platform.store.get('reboots', first['operation_id'])
    old['status'] = 'VERIFIED'
    app.state.platform.store.put('reboots', first['operation_id'], old)
    second = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'Second explicit synthetic command'})
    assert second.status_code == 200
    assert second.json()['operation_id'] != first['operation_id']
