import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from platform_api.app import create_app
from platform_api.config import Settings
from platform_api.models import PlanRequest
from platform_api.planner import Planner
from platform_api.security import password_hash
from platform_api.store import stamp, uid, utcnow
from test_platform import env, task, definition, register


def test_cross_device_cannot_register_into_other_assignment(env):
    web, r, h, app = env
    a = task(web, r)['assignments'][0]['id']
    code = web.post('/api/enrollment-tokens', json={'group_name': 'other'}).json()['token']
    r2 = web.post('/agent/enroll', json={'enrollment_token': code, 'name': 'Other', 'hostname': 'OTHER', 'os_version': 'test', 'agent_version': '0.1', 'capabilities': {}}).json()
    headers = {'Authorization': 'Bearer ' + r2['device_token']}
    assert register(web, headers, a).status_code == 404


def test_viewer_cannot_create_or_reboot(env):
    web, r, h, app = env
    p = app.state.platform
    id = uid()
    p.store.put('users', id, {'id': id, 'username': 'viewer', 'password_hash': password_hash('viewer-password-123'), 'role': 'viewer', 'groups': ['pilot'], 'disabled': False})
    viewer = TestClient(app)
    viewer.post('/api/login', json={'username': 'viewer', 'password': 'viewer-password-123'})
    assert viewer.post('/api/tasks', json={'title': 'x', 'prompt': 'x', 'robot_ids': [r['robot_id']], 'allowed_tools': ['cpu.sample']}).status_code == 403
    assert viewer.post(f"/api/robots/{r['robot_id']}/reboot", json={'reason': 'x'}).status_code == 403


def test_scope_group_cannot_read_other_devices(env):
    web, r, h, app = env
    p = app.state.platform
    id = uid()
    p.store.put('users', id, {'id': id, 'username': 'limited', 'password_hash': password_hash('limited-password-123'), 'role': 'owner', 'groups': ['other'], 'disabled': False})
    viewer = TestClient(app)
    viewer.post('/api/login', json={'username': 'limited', 'password': 'limited-password-123'})
    assert viewer.get('/api/robots').json() == []
    t = task(web, r)
    assert viewer.get(f"/api/tasks/{t['id']}/results").status_code == 404


def test_stop_survives_parent_pause_resume(env):
    web, r, h, app = env
    t = task(web, r)
    reg = register(web, h, t['assignments'][0]['id']).json()
    web.post(f"/api/triggers/{reg['trigger_id']}/control", json={'action': 'stop'})
    web.post(f"/api/tasks/{t['id']}/control", json={'action': 'pause'})
    web.post(f"/api/tasks/{t['id']}/control", json={'action': 'resume'})
    assert web.get('/api/triggers').json()[0]['desired_state'] == 'DISABLED'


def test_old_revision_update_rejected(env):
    web, r, h, app = env
    t = task(web, r); reg = register(web, h, t['assignments'][0]['id']).json()
    d = reg['definition']; d['interval_seconds'] = 10
    assert web.put(f"/api/triggers/{reg['trigger_id']}", json={'base_revision': 1, 'definition': d}).status_code == 200
    d['interval_seconds'] = 15
    assert web.put(f"/api/triggers/{reg['trigger_id']}", json={'base_revision': 1, 'definition': d}).status_code == 409


def test_result_occurrence_dedups_even_new_event_id(env):
    web, r, h, app = env
    a = task(web, r)['assignments'][0]['id']; reg = register(web, h, a).json()
    body = {'event_id': uid(), 'assignment_id': a, 'trigger_id': reg['trigger_id'], 'occurrence_id': uid(), 'type': 'execution_result', 'data': {'outcome': 'success', 'tool_results': [{'tool': 'cpu.sample', 'data': {'value': 30, 'unit': '%'}}]}}
    assert web.post('/agent/events', headers=h, json=body).status_code == 200
    body['event_id'] = uid()
    assert web.post('/agent/events', headers=h, json=body).json()['duplicate']
    assert len(app.state.platform.store.all('results')) == 1


def test_model_key_never_returned_or_audited_plaintext(env):
    web, r, h, app = env
    body = {'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test', 'model_api_key': 'secret-for-local-test'}
    response = web.put('/api/settings', json=body)
    assert response.status_code == 200
    assert 'secret-for-local-test' not in response.text
    assert 'secret-for-local-test' not in web.get('/api/settings').text
    assert 'secret-for-local-test' not in json.dumps(app.state.platform.store.all('settings'))
    assert 'secret-for-local-test' not in json.dumps(app.state.platform.store.all('events'))


def test_nonapproved_remote_model_and_csrf_rejected(env):
    web, r, h, app = env
    assert web.put('/api/settings', json={'model_base_url': 'https://external.example/v1', 'model_name': 'x'}).status_code == 400
    assert web.post('/api/enrollment-tokens', headers={'Origin': 'https://evil.example'}, json={'group_name': 'x'}).status_code == 403


def test_langgraph_plan_scoped_and_checkpointed(env):
    web, r, h, app = env
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test'})
    t = task(web, r)
    p = app.state.platform
    planner = Planner(p)
    planner.gateway = lambda messages, structured=True: json.dumps({'triggers': [definition()]})
    result = planner.plan(r['robot_id'], PlanRequest(assignment_id=t['assignments'][0]['id']))
    assert result['model_used']
    assert p.store.get('plans', t['assignments'][0]['id'])['plan']['triggers'][0]['script']['steps'][0]['tool'] == 'cpu.sample'
    assert p.config.data_dir.joinpath('agent-checkpoints.db').exists()
    restored = Planner(p).plan(r['robot_id'], PlanRequest(assignment_id=t['assignments'][0]['id']))
    assert restored['plan'] == result['plan']


def test_invalid_model_plan_has_bounded_persisted_repairs(env):
    web, r, h, app = env
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test'})
    a = task(web, r)['assignments'][0]['id']
    p = app.state.platform; planner = Planner(p)
    count = []
    def bad(messages, structured=True):
        count.append(1)
        return json.dumps({'triggers': [definition('computer.reboot')]})
    planner.gateway = bad
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        planner.plan(r['robot_id'], PlanRequest(assignment_id=a))
    assert len(count) == 3
    assert p.store.get('assignments', a)['repair_count'] == 3
    assert p.store.get('assignments', a)['status'] == 'NEEDS_CENTRAL_ACTION'
    assert p.store.all('approvals')[0]['status'] == 'PENDING'
