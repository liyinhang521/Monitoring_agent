from test_platform import env


def heartbeat(web, headers):
    return web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'test', 'service_instance_id': 'test', 'capabilities': {}})


def test_revoked_robot_can_be_restored_and_heartbeats_again(env):
    web, device, headers, app = env
    p = app.state.platform
    id = device['robot_id']
    assert web.post(f'/api/robots/{id}/revoke', json={}).status_code == 200
    assert heartbeat(web, headers).status_code == 403
    restored = web.post(f'/api/robots/{id}/restore', json={})
    assert restored.status_code == 200
    assert restored.json()['revoked'] is False
    assert 'token_hash' not in restored.json()
    assert heartbeat(web, headers).status_code == 200
    assert p.store.get('robots', id)['revoked'] is False
    assert [row['type'] for row in p.store.all('events')].count('robot_restored') == 1


def test_restore_keeps_the_existing_device_credential(env):
    web, device, _, app = env
    id = device['robot_id']
    before = app.state.platform.store.get('robots', id)['token_hash']
    assert web.post(f'/api/robots/{id}/revoke', json={}).status_code == 200
    assert web.post(f'/api/robots/{id}/restore', json={}).status_code == 200
    assert app.state.platform.store.get('robots', id)['token_hash'] == before


def test_restore_rejects_robots_that_are_not_revoked(env):
    web, device, _, app = env
    id = device['robot_id']
    assert web.post(f'/api/robots/{id}/restore', json={}).status_code == 409
    assert app.state.platform.store.get('robots', id)['revoked'] is False


def test_only_admin_can_restore_and_unknown_robot_is_not_found(env):
    web, device, _, app = env
    id = device['robot_id']
    assert web.post('/api/robots/missing/restore', json={}).status_code == 404
    assert web.post(f'/api/robots/{id}/revoke', json={}).status_code == 200
    assert web.post('/api/users', json={'username': 'viewer', 'password': 'test-password-1234', 'role': 'viewer', 'groups': ['pilot']}).status_code == 200
    assert web.post('/api/logout', json={}).status_code == 200
    assert web.post('/api/login', json={'username': 'viewer', 'password': 'test-password-1234'}).status_code == 200
    assert web.post(f'/api/robots/{id}/restore', json={}).status_code == 403
    assert app.state.platform.store.get('robots', id)['revoked'] is True
    assert web.post('/api/logout', json={}).status_code == 200
    assert web.post('/api/login', json={'username': 'admin', 'password': 'a-test-password-1234'}).status_code == 200
    assert web.post(f'/api/robots/{id}/restore', json={}).status_code == 200
