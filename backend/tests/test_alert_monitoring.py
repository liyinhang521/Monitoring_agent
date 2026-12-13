from platform_api.store import stamp
from test_platform import env, task, register
from test_autonomous_operations import operations, emit, mail


def test_stopped_task_closes_acknowledged_legacy_warning_without_recovery_mail(operations):
    web, robot, headers, p = operations
    mail(web)
    t = task(web, robot)
    trigger = register(web, headers, t['assignments'][0]['id']).json()
    id = trigger['trigger_id'] + ':execution'
    with p.store.tx() as c:
        p.store.put('alerts', id, {'id': id, 'robot_id': robot['robot_id'],
                                 'task_id': t['id'], 'trigger_id': trigger['trigger_id'],
                                 'status': 'ACKNOWLEDGED', 'reason': 'Legacy failure',
                                 'created_at': stamp(), 'last_seen': stamp()}, c)
    assert web.post(f"/api/tasks/{t['id']}/control", json={'action': 'stop'}).status_code == 200
    p.operations.sweep()
    alert = p.store.get('alerts', id)
    assert alert['status'] == 'CLOSED'
    assert alert['acknowledged'] is True
    assert alert['reason'] == 'Legacy failure'
    assert web.get('/api/overview').json()['alerts'] == 0
    assert not p.store.all('notifications')


def test_disabled_monitor_rule_closes_its_warning(operations):
    web, robot, headers, p = operations
    a = task(web, robot)['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    emit(web, headers, a, trigger, 'failed-rule', 'trigger_error', reason='Read failed')
    id = trigger['trigger_id'] + ':execution'
    assert web.post(f"/api/triggers/{trigger['trigger_id']}/control", json={'action': 'stop'}).status_code == 200
    p.operations.sweep()
    assert p.store.get('alerts', id)['status'] == 'CLOSED'


def test_active_acknowledged_fault_stays_open_until_matching_recovery(operations):
    web, robot, headers, p = operations
    a = task(web, robot)['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    emit(web, headers, a, trigger, 'fault-before-recovery', 'trigger_error', reason='Read failed')
    id = trigger['trigger_id'] + ':execution'
    web.post(f'/api/alerts/{id}/ack', json={})
    p.operations.sweep()
    assert p.store.get('alerts', id)['status'] == 'OPEN'
    emit(web, headers, a, trigger, 'matching-recovery', 'execution_result', outcome='success',
         tool_results=[{'tool': 'cpu.sample', 'data': {'value': 25, 'unit': '%'}}])
    assert p.store.get('alerts', id)['status'] == 'RESOLVED'
    assert web.get('/api/overview').json()['alerts'] == 0


def test_warning_list_uses_hostname_and_linked_monitor_title(operations):
    web, robot, headers, p = operations
    t = task(web, robot)
    trigger = register(web, headers, t['assignments'][0]['id']).json()
    with p.store.tx() as c:
        r = p.store.get('robots', robot['robot_id'], c)
        r['name'] = 'Broken display alias'
        p.store.put('robots', r['id'], r, c)
        p.operations.open_alert('monitor-label', r['id'], 'Execution error', 'Read failed', c,
                                task_id=t['id'], trigger_id=trigger['trigger_id'])
    row = next(a for a in web.get('/api/alerts').json() if a['id'] == 'monitor-label')
    assert row['robot_name'] == 'TEST'
    assert row['task_title'] == 'CPU test'


def test_monitor_details_resolve_legacy_links_and_return_only_latest_five_results(operations):
    web, robot, headers, p = operations
    t = task(web, robot)
    a = t['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    unrelated = task(web, robot)['assignments'][0]
    unrelated_trigger = register(web, headers, unrelated['id'], did='10000000-0000-0000-0000-000000000002').json()
    for i in range(7):
        emit(web, headers, a, trigger, f'sample-{i}', 'execution_result', outcome='success',
             tool_results=[{'tool': 'cpu.sample', 'data': {'value': i, 'unit': '%'}}])
    emit(web, headers, unrelated, unrelated_trigger, 'other-monitor', 'execution_result', outcome='success')
    with p.store.tx() as c:
        p.operations.open_alert('legacy-details', robot['robot_id'], 'Read error', 'Read failed', c,
                                task_id=t['id'], trigger_id=trigger['trigger_id'])
    response = web.get('/api/alerts/legacy-details')
    assert response.status_code == 200, response.text
    detail = response.json()
    assert detail['robot']['hostname'] == 'TEST'
    assert detail['monitor']['task']['title'] == 'CPU test'
    assert detail['monitor']['assignment']['id'] == a['id']
    assert [r['id'] for r in detail['monitor']['triggers']] == [trigger['trigger_id']]
    assert [r['data']['tool_results'][0]['data']['value'] for r in detail['results']] == [6, 5, 4, 3, 2]
    assert 'token_hash' not in detail['robot']
    assert len(p.store.find('results', 'assignment_id', a['id'])) == 7


def test_monitor_details_enforce_device_visibility(operations):
    web, robot, headers, p = operations
    with p.store.tx() as c:
        p.operations.open_alert('private-monitor', robot['robot_id'], 'Private monitor', 'Read failed', c)
    assert web.post('/api/users', json={'username': 'outside-viewer', 'password': 'test-viewer-password-1234',
                                      'role': 'viewer', 'groups': []}).status_code == 200
    web.post('/api/logout', json={})
    web.post('/api/login', json={'username': 'outside-viewer', 'password': 'test-viewer-password-1234'})
    assert web.get('/api/alerts/private-monitor').status_code == 404
    assert web.get('/api/alerts').json() == []


def test_monitor_details_hide_task_scope_outside_viewers_device_groups(operations):
    web, robot, headers, p = operations
    t = task(web, robot)
    trigger = register(web, headers, t['assignments'][0]['id']).json()
    with p.store.tx() as c:
        row = p.store.get('tasks', t['id'], c)
        row['robot_ids'].append('inaccessible-device')
        p.store.put('tasks', row['id'], row, c)
        p.operations.open_alert('mixed-scope', robot['robot_id'], 'Read error', 'Read failed', c,
                                task_id=t['id'], trigger_id=trigger['trigger_id'])
    web.post('/api/users', json={'username': 'pilot-viewer', 'password': 'test-viewer-password-1234',
                               'role': 'viewer', 'groups': ['pilot']})
    web.post('/api/logout', json={})
    web.post('/api/login', json={'username': 'pilot-viewer', 'password': 'test-viewer-password-1234'})
    response = web.get('/api/alerts/mixed-scope')
    assert response.status_code == 200
    detail = response.json()
    assert detail['monitor']['task'] is None
    assert detail['monitor']['assignment'] is None
    assert detail['monitor']['triggers'] == []
    assert detail['results'] == []
    assert detail['alert']['task_title'] is None
