import base64
from datetime import timedelta
import json

import pytest

from platform_api.store import stamp, uid, utcnow
from test_platform import env, task, register


def control(web, id, action):
    return web.post(f'/api/tasks/{id}/control', json={'action': action})


def snapshot(web, headers):
    response = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'test', 'service_instance_id': 'test', 'capabilities': {}})
    assert response.status_code == 200
    return json.loads(base64.b64decode(response.json()['payload']))


def test_stop_start_creates_fresh_assignments_and_rules_with_original_authorization(env):
    web, robot, headers, app = env
    p = app.state.platform
    original = task(web, robot)
    old = original['assignments'][0]
    registered = register(web, headers, old['id']).json()
    trigger = p.store.get('triggers', registered['trigger_id'])
    assert control(web, original['id'], 'stop').status_code == 200
    assert p.store.get('assignments', old['id'])['desired_state'] == 'STOPPED'
    assert p.store.get('triggers', trigger['id'])['desired_state'] == 'DISABLED'
    assert control(web, original['id'], 'start').status_code == 200
    current = web.get('/api/tasks').json()[0]
    assert current['id'] == original['id'] and current['status'] == 'RUNNING' and current['task_revision'] == 2
    assert len(current['assignments']) == 1
    assignment = current['assignments'][0]
    assert assignment['id'] != old['id'] and assignment['desired_state'] == 'RUNNING'
    assert assignment['allowed_tools'] == old['allowed_tools']
    assert assignment['allowed_paths'] == old['allowed_paths']
    active = [t for t in p.store.all('triggers') if t['assignment_id'] == assignment['id']]
    assert len(active) == 1 and active[0]['desired_state'] == 'ENABLED'
    assert active[0]['definition'] == trigger['definition']
    assert active[0]['authorization_ref'] == f"{assignment['id']}:2"
    assert p.store.get('assignments', old['id'])['desired_state'] == 'STOPPED'
    assert p.store.get('triggers', trigger['id'])['desired_state'] == 'DISABLED'
    signed = snapshot(web, headers)
    assert any(a['id'] == assignment['id'] and a['desired_state'] == 'RUNNING' for a in signed['assignments'])
    assert control(web, original['id'], 'start').status_code == 200
    assert len(p.store.all('assignments')) == 2
    assert control(web, original['id'], 'stop').status_code == 200
    latest = p.store.get('assignments', assignment['id'])
    assert web.post('/agent/events', headers=headers, json={'event_id': uid(), 'assignment_id': latest['id'], 'type': 'task_state', 'data': {'status': 'STOPPED', 'control_seq': latest['control_seq']}}).status_code == 200
    assert control(web, original['id'], 'start').status_code == 200
    assert web.get('/api/tasks').json()[0]['task_revision'] == 3
    assert len(web.get('/api/tasks').json()[0]['assignments']) == 1


def test_paused_task_starts_without_duplicate_assignments_and_disabled_rules_stay_disabled(env):
    web, robot, headers, app = env
    t = task(web, robot); old = t['assignments'][0]['id']
    trigger_id = register(web, headers, old).json()['trigger_id']
    assert web.post(f'/api/triggers/{trigger_id}/control', json={'action': 'stop'}).status_code == 200
    assert control(web, t['id'], 'pause').status_code == 200
    assert control(web, t['id'], 'start').status_code == 200
    assert len(app.state.platform.store.all('assignments')) == 1
    assert control(web, t['id'], 'stop').status_code == 200
    assert control(web, t['id'], 'start').status_code == 200
    latest = web.get('/api/tasks').json()[0]['assignments'][0]['id']
    assert next(r for r in app.state.platform.store.all('triggers') if r['assignment_id'] == latest)['desired_state'] == 'DISABLED'


def test_legacy_stopped_tasks_recover_without_reviving_explicitly_disabled_rules(env):
    web, robot, headers, app = env
    p = app.state.platform
    t = task(web, robot); a = t['assignments'][0]['id']
    trigger_id = register(web, headers, a).json()['trigger_id']
    assert control(web, t['id'], 'stop').status_code == 200
    trigger = p.store.get('triggers', trigger_id); trigger.pop('state_before_task_stop')
    p.store.put('triggers', trigger_id, trigger)
    assert control(web, t['id'], 'start').status_code == 200
    latest = web.get('/api/tasks').json()[0]['assignments'][0]['id']
    assert next(r for r in p.store.all('triggers') if r['assignment_id'] == latest)['desired_state'] == 'ENABLED'


def test_delete_stops_removes_from_list_and_retains_results_idempotently(env):
    web, robot, headers, app = env
    p = app.state.platform
    t = task(web, robot); a = t['assignments'][0]['id']
    trigger_id = register(web, headers, a).json()['trigger_id']
    result = {'id': uid(), 'task_id': t['id'], 'robot_id': robot['robot_id'], 'assignment_id': a, 'data': {'outcome': 'success'}, 'received_at': stamp()}
    p.store.put('results', result['id'], result)
    assert web.post(f"/api/tasks/{t['id']}/delete", json={}).status_code == 200
    assert web.get('/api/tasks').json() == []
    assert p.store.get('tasks', t['id'])['archived']
    assert p.store.get('assignments', a)['desired_state'] == 'STOPPED'
    assert p.store.get('triggers', trigger_id)['desired_state'] == 'DISABLED'
    assert web.get(f"/api/tasks/{t['id']}/results").json()[0]['id'] == result['id']
    assert control(web, t['id'], 'start').status_code == 409
    assert web.post(f"/api/tasks/{t['id']}/delete", json={}).status_code == 200
    assert len([e for e in p.store.all('events') if e['type'] == 'task_deleted']) == 1


@pytest.mark.parametrize('blocked', ['expired', 'revoked'])
def test_start_rejects_expired_tasks_and_revoked_devices_without_new_assignments(env, blocked):
    web, robot, _, app = env
    p = app.state.platform; t = task(web, robot)
    assert control(web, t['id'], 'stop').status_code == 200
    if blocked == 'expired':
        row = p.store.get('tasks', t['id']); row['valid_until'] = (utcnow() - timedelta(minutes=1)).isoformat()
        p.store.put('tasks', t['id'], row)
    else:
        assert web.post(f"/api/robots/{robot['robot_id']}/revoke", json={}).status_code == 200
    assert control(web, t['id'], 'start').status_code == 409
    assert p.store.get('tasks', t['id'])['status'] == 'STOPPED'
    assert len(p.store.all('assignments')) == 1


def test_old_success_does_not_satisfy_dependency_after_source_restart(env):
    web, robot, headers, app = env
    p = app.state.platform; source = task(web, robot)
    dependent = web.post('/api/tasks', json={'title': 'Dependent', 'prompt': 'Monitor after source', 'robot_ids': [robot['robot_id']], 'allowed_tools': ['cpu.sample'], 'depends_on_task_id': source['id']}).json()
    old = {'id': uid(), 'task_id': source['id'], 'assignment_id': source['assignments'][0]['id'], 'data': {'outcome': 'success'}, 'received_at': stamp()}
    p.store.put('results', old['id'], old)
    assert control(web, source['id'], 'stop').status_code == 200
    assert control(web, source['id'], 'start').status_code == 200
    state = snapshot(web, headers)
    assert next(a for a in state['assignments'] if a['task_id'] == dependent['id'])['desired_state'] == 'PAUSED'
    current = next(a for a in state['assignments'] if a['task_id'] == source['id'] and a['task_revision'] == 2)
    new = old | {'id': uid(), 'assignment_id': current['id']}
    p.store.put('results', new['id'], new)
    state = snapshot(web, headers)
    assert next(a for a in state['assignments'] if a['task_id'] == dependent['id'])['desired_state'] == 'RUNNING'


def test_viewers_cannot_start_stop_or_delete_and_missing_tasks_are_rejected(env):
    web, robot, _, app = env
    t = task(web, robot)
    assert web.post('/api/tasks/missing/delete', json={}).status_code == 404
    assert web.post('/api/users', json={'username': 'viewer', 'password': 'viewer-password-1234', 'role': 'viewer', 'groups': ['pilot']}).status_code == 200
    assert web.post('/api/logout', json={}).status_code == 200
    assert web.post('/api/login', json={'username': 'viewer', 'password': 'viewer-password-1234'}).status_code == 200
    for action in ('start', 'stop'):
        assert control(web, t['id'], action).status_code == 403
    assert web.post(f"/api/tasks/{t['id']}/delete", json={}).status_code == 403
    assert app.state.platform.store.get('tasks', t['id'])['status'] == 'RUNNING'


def test_start_never_replays_single_reboot_and_delete_cannot_hide_dispatched_operation(env):
    web, robot, headers, app = env
    p = app.state.platform
    op = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'Synthetic only'}).json()
    assert control(web, op['task_id'], 'start').status_code == 409
    snapshot(web, headers)
    assert web.post(f"/api/tasks/{op['task_id']}/delete", json={}).status_code == 409
    assert not p.store.get('tasks', op['task_id']).get('archived')
    assert len(p.store.all('reboots')) == 1


def test_start_rolls_back_if_saved_rule_exceeds_current_authorization(env):
    web, robot, headers, app = env
    p = app.state.platform; t = task(web, robot)
    register(web, headers, t['assignments'][0]['id'])
    assert control(web, t['id'], 'stop').status_code == 200
    row = p.store.get('tasks', t['id']); row['allowed_tools'] = ['process.list']
    p.store.put('tasks', t['id'], row)
    assert control(web, t['id'], 'start').status_code == 403
    assert p.store.get('tasks', t['id'])['status'] == 'STOPPED'
    assert p.store.get('tasks', t['id'])['task_revision'] == 1
    assert len(p.store.all('assignments')) == 1


def test_start_waits_for_stop_confirmation_or_original_lease_expiry(env):
    web, robot, headers, app = env
    p = app.state.platform; t = task(web, robot)
    snapshot(web, headers)
    assert control(web, t['id'], 'stop').status_code == 200
    assert control(web, t['id'], 'start').status_code == 409
    snapshot(web, headers)
    assert control(web, t['id'], 'start').status_code == 409
    assert len(p.store.all('assignments')) == 1
    old = p.store.get('assignments', t['assignments'][0]['id'])
    old['stop_lease_until'] = (utcnow() - timedelta(seconds=1)).isoformat()
    p.store.put('assignments', old['id'], old)
    assert control(web, t['id'], 'start').status_code == 200
