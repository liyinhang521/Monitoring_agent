from datetime import timedelta

import pytest

from platform_api.store import utcnow
from test_platform import env


def test_rename_persists_without_changing_identity_profile_tasks_or_heartbeat(env):
    web, device, headers, app = env
    p = app.state.platform
    id = device['robot_id']
    assert web.put(f'/api/robots/{id}/profile', json={'alias': 'ops', 'role': '运维'}).status_code == 200
    task = web.post('/api/tasks', json={'title': 'CPU', 'prompt': 'Monitor CPU', 'robot_ids': [id], 'allowed_tools': ['cpu.sample']}).json()
    before = p.store.get('robots', id)
    profile = p.store.get('robot_profiles', id)
    response = web.put(f'/api/robots/{id}/name', json={'name': '  办公助手  '})
    assert response.status_code == 200
    assert response.json()['name'] == '办公助手'
    assert 'token_hash' not in response.json()
    assert response.json()['profile'] == profile
    assert p.store.get('robots', id) == before | {'name': '办公助手'}
    assert p.store.get('robot_profiles', id) == profile
    assert web.get('/api/tasks').json()[0]['id'] == task['id']
    assert web.get('/api/tasks').json()[0]['robot_ids'] == [id]
    assert web.get('/api/robots').json()[0]['name'] == '办公助手'
    assert web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'test', 'service_instance_id': 'test', 'capabilities': {}}).status_code == 200
    assert p.store.get('robots', id)['name'] == '办公助手'
    audits = [row for row in p.store.all('events') if row.get('type') == 'robot_renamed']
    assert len(audits) == 1
    assert audits[0]['data'] == {'old_name': before['name'], 'name': '办公助手'}


@pytest.mark.parametrize('name', ['', '   ', 'a' * 129, 'bad\nname', 'bad\tname', 'bad\x00name', 'bad\x7fname'])
def test_rename_rejects_invalid_names_without_writing(env, name):
    web, device, _, app = env
    before = app.state.platform.store.get('robots', device['robot_id'])
    response = web.put(f"/api/robots/{device['robot_id']}/name", json={'name': name})
    assert response.status_code == 422
    assert app.state.platform.store.get('robots', device['robot_id']) == before


def test_only_admin_can_rename_and_missing_or_revoked_robot_cannot_be_changed(env):
    web, device, _, app = env
    endpoint = f"/api/robots/{device['robot_id']}/name"
    assert web.put('/api/robots/missing/name', json={'name': 'new'}).status_code == 404
    before = app.state.platform.store.get('robots', device['robot_id'])
    assert web.post('/api/users', json={'username': 'viewer', 'password': 'test-password-1234', 'role': 'viewer', 'groups': ['pilot']}).status_code == 200
    assert web.post('/api/logout', json={}).status_code == 200
    assert web.put(endpoint, json={'name': 'new'}).status_code == 401
    assert web.post('/api/login', json={'username': 'viewer', 'password': 'test-password-1234'}).status_code == 200
    assert web.put(endpoint, json={'name': 'new'}).status_code == 403
    assert app.state.platform.store.get('robots', device['robot_id']) == before
    assert web.post('/api/logout', json={}).status_code == 200
    assert web.post('/api/login', json={'username': 'admin', 'password': 'a-test-password-1234'}).status_code == 200
    assert web.post(f"/api/robots/{device['robot_id']}/revoke", json={}).status_code == 200
    assert web.put(endpoint, json={'name': 'new'}).status_code == 409


def test_offline_robot_can_be_renamed_and_chat_uses_new_name_with_existing_alias(env, monkeypatch):
    web, device, _, app = env
    p = app.state.platform
    monkeypatch.setattr(p.agent_hub, 'schedule', lambda id: None)
    id = device['robot_id']
    assert web.put(f'/api/robots/{id}/profile', json={'alias': 'ops'}).status_code == 200
    before = p.store.get('robots', id)
    before['last_seen'] = (utcnow() - timedelta(minutes=10)).isoformat()
    p.store.put('robots', id, before)
    response = web.put(f'/api/robots/{id}/name', json={'name': '离线助手'})
    assert response.status_code == 200
    assert response.json()['status'] == 'OFFLINE'
    reply = web.post('/api/chat', json={'target': 'leader', 'message': '@ops 检查 CPU', 'agent_mode': True})
    assert reply.status_code == 200
    assert reply.json()['runs'][0]['robot_name'] == '离线助手'
    conversation_id = reply.json()['conversation_id']
    assert web.put(f'/api/robots/{id}/name', json={'name': '新助手'}).status_code == 200
    conversation = web.get(f'/api/conversations/{conversation_id}').json()
    assert conversation['runs'][0]['robot_name'] == '新助手'
    assert conversation['runs'][0]['robot_id'] == id
    assert conversation['runs'][0]['alias'] == 'ops'
