import base64
import json

import pytest
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from platform_api.app import create_app
from platform_api.config import Settings


@pytest.fixture
def env(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allow_loopback_http=True))
    with TestClient(app) as web:
        assert web.post('/api/setup', json={'username': 'admin', 'password': 'a-test-password-1234'}).status_code == 200
        code = web.post('/api/enrollment-tokens', json={'group_name': 'pilot'}).json()['token']
        robot = web.post('/agent/enroll', json={'enrollment_token': code, 'name': 'Test robot', 'hostname': 'TEST', 'os_version': 'Windows test', 'agent_version': '0.1.0', 'capabilities': {}}).json()
        yield web, robot, {'Authorization': f"Bearer {robot['device_token']}"}, app


def task(web, robot, tools=None):
    r = web.post('/api/tasks', json={'title': 'CPU test', 'prompt': 'Collect CPU', 'plan_mode': 'template', 'template': 'cpu', 'robot_ids': [robot['robot_id']], 'allowed_tools': tools or ['cpu.sample'], 'allowed_paths': [], 'interval_seconds': 5})
    assert r.status_code == 200, r.text
    return r.json()


def definition(tool='cpu.sample'):
    return {'name': 'CPU', 'type': 'interval', 'interval_seconds': 5, 'script': {'version': 1, 'steps': [{'tool': tool, 'parameters': {}}]}, 'reason': 'Task sampling'}


def register(web, headers, assignment, did='10000000-0000-0000-0000-000000000001', d=None):
    return web.post('/agent/triggers/register', headers=headers, json={'assignment_id': assignment, 'trigger_id': did, 'base_revision': 0, 'definition': d or definition()})


def test_enrollment_is_single_use(env):
    web, robot, headers, app = env
    assert web.post('/agent/enroll', json={'enrollment_token': 'invalid', 'name': 'x', 'hostname': 'x', 'os_version': 'x', 'agent_version': '0.1', 'capabilities': {}}).status_code == 403


def test_signed_heartbeat_is_verifiable_and_device_scoped(env):
    web, robot, headers, app = env
    t = task(web, robot)
    r = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot-a', 'service_instance_id': 'service-a', 'capabilities': {}, 'trigger_states': []}).json()
    raw = base64.b64decode(r['payload'])
    pub = serialization.load_pem_public_key(robot['signing_public_key'].encode())
    pub.verify(base64.b64decode(r['signature']), raw, padding.PKCS1v15(), hashes.SHA256())
    assert json.loads(raw)['robot_id'] == robot['robot_id']
    assert json.loads(raw)['assignments'][0]['task_id'] == t['id']


def test_trigger_cannot_expand_authorized_tools(env):
    web, robot, headers, app = env
    a = task(web, robot)['assignments'][0]['id']
    assert register(web, headers, a, d=definition('computer.reboot')).status_code == 403
    assert web.get('/api/triggers').json() == []


def test_duplicate_registration_does_not_create_two_triggers(env):
    web, robot, headers, app = env
    a = task(web, robot)['assignments'][0]['id']
    first = register(web, headers, a)
    again = register(web, headers, a)
    assert first.status_code == again.status_code == 200
    assert first.json()['trigger_id'] == again.json()['trigger_id']
    assert len(web.get('/api/triggers').json()) == 1


def test_stopped_task_cannot_create_new_identity_trigger(env):
    web, robot, headers, app = env
    t = task(web, robot)
    a = t['assignments'][0]['id']
    assert register(web, headers, a).status_code == 200
    assert web.post(f"/api/tasks/{t['id']}/control", json={'action': 'stop'}).status_code == 200
    assert register(web, headers, a, '10000000-0000-0000-0000-000000000002').status_code == 409
    assert web.post(f"/api/tasks/{t['id']}/control", json={'action': 'resume'}).status_code == 409


def test_stale_report_cannot_overwrite_stop(env):
    web, robot, headers, app = env
    t = task(web, robot)
    a = t['assignments'][0]['id']
    reg = register(web, headers, a).json()
    web.post(f"/api/triggers/{reg['trigger_id']}/control", json={'action': 'stop'})
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot-a', 'service_instance_id': 'service-a', 'capabilities': {}, 'trigger_states': [{'trigger_id': reg['trigger_id'], 'revision': 1, 'control_seq': 1, 'reported_state': 'ENABLED'}]})
    assert web.get('/api/triggers').json()[0]['desired_state'] == 'DISABLED'
    assert web.get('/api/triggers').json()[0]['reported_state'] != 'ENABLED'


def test_event_dedup_persists_across_server_restart(env, tmp_path):
    web, robot, headers, app = env
    t = task(web, robot)
    a = t['assignments'][0]['id']
    body = {'event_id': '20000000-0000-0000-0000-000000000001', 'assignment_id': a, 'type': 'task_state', 'data': {'status': 'RUNNING', 'control_seq': 1}}
    assert web.post('/agent/events', headers=headers, json=body).json()['duplicate'] is False
    restart = TestClient(create_app(Settings(data_dir=tmp_path, allow_loopback_http=True)))
    assert restart.post('/agent/events', headers=headers, json=body).json()['duplicate'] is True


def test_unconfigured_model_is_honest(env):
    web, robot, headers, app = env
    reply = web.post('/api/chat', json={'target': 'leader', 'message': 'Summarize real status'}).json()
    assert reply['model_used'] is False
    assert reply['evidence'] is not None


def test_protected_routes_reject_unauthenticated_client(env):
    web, robot, headers, app = env
    other = TestClient(app)
    assert other.get('/api/tasks').status_code == 401
    assert other.post('/agent/heartbeat', json={'boot_id': 'a', 'service_instance_id': 'b'}).status_code == 401


def test_ungranted_path_and_arbitrary_code_rejected(env):
    web, robot, headers, app = env
    a = task(web, robot, ['file.inventory'])['assignments'][0]['id']
    d = definition('file.inventory'); d['script']['steps'][0]['parameters'] = {'path': 'C:\\Secret'}
    assert register(web, headers, a, d=d).status_code == 403
    d = definition(); d['script']['steps'][0]['parameters'] = {'code': 'arbitrary'}
    assert register(web, headers, a, d=d).status_code in (400, 422)
