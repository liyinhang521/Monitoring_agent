from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from platform_api.store import stamp, uid, utcnow
from test_agent_hub import agents, send
from test_platform import env, register, task
from test_task_lifecycle import snapshot


def record(store, kind, id, task_id, robot, time, **extra):
    row = {'id': id, 'task_id': task_id, 'robot_id': robot, 'created_at': time, 'received_at': time,
           'type': 'execution_result' if kind == 'results' else 'trigger_fired',
           'data': {'outcome': 'success'} if kind == 'results' else {}, **extra}
    store.put(kind, id, row)
    return row


def test_trace_retention_offline_replay_and_archived_task(env):
    web, robot, headers, app = env
    p = app.state.platform
    t = task(web, robot)
    a = t['assignments'][0]['id']
    rule = register(web, headers, a).json()['trigger_id']
    event = dict(event_id=uid(), assignment_id=a, trigger_id=rule, occurrence_id=uid(), type='execution_result',
                 data={'outcome': 'success', 'tool_results': [{'tool': 'cpu.sample', 'data': {'value': 23}}]})
    web.post('/agent/events', headers=headers, json=event).raise_for_status()
    web.post('/agent/events', headers=headers, json=event | {'event_id': uid(), 'type': 'trigger_fired'}).raise_for_status()
    path = '/api/history'
    trace = web.get(path, params={'occurrence_id': event['occurrence_id']}).json()['items']
    assert {e['type'] for e in trace} == {'execution_result', 'trigger_fired'} and len(trace) == 2
    assert not any('detail' in e for e in trace)
    result = next(e for e in trace if e['type'] == 'execution_result')
    detail_url = f"{path}/{result['key']}"
    detail = web.get(detail_url).json()['detail']
    assert detail['assignment_id'] == a and detail['trigger_id'] == rule and detail['data']['tool_results'][0]['data']['value'] == 23
    web.post(f"/api/tasks/{t['id']}/delete", json={}).raise_for_status()
    assert web.get('/api/tasks').json() == [] and web.get(detail_url).json()['archived']
    old = (utcnow() - timedelta(days=3)).isoformat()
    for kind in ('events', 'results'):
        for row in p.store.find(kind, 'task_id', t['id']):
            row.update(received_at=old, created_at=old)
            p.store.put(kind, row['id'], row)
    p.store.put('events', 'audit', {'id': 'audit', 'type': 'login', 'created_at': old, 'data': {}})
    web.put('/api/settings', json={'model_base_url': '', 'model_name': '', 'data_retention_days': 2}).raise_for_status()
    assert web.get(detail_url).status_code == 404
    assert not web.get(path, params={'task_id': t['id']}).json()['items']
    p.operations.sweep()
    assert not p.store.find('events', 'task_id', t['id']) and not p.store.find('results', 'task_id', t['id'])
    assert p.store.get('events', 'audit') and p.store.get('assignments', a)
    assert web.post('/agent/events', headers=headers, json=event).json()['duplicate']
    assert not p.store.find('results', 'task_id', t['id'])


def test_history_paginates_without_global_cutoff_and_hides_cross_group_tasks(agents):
    web, first, second, _, p, _, _, _ = agents
    allowed = task(web, first)['id']
    r1, r2 = first['robot_id'], second['robot_id']
    other = p.store.get('robots', r2)
    other['group_name'] = 'other'
    p.store.put('robots', r2, other)
    multi = web.post('/api/tasks', json={'title': 'shared', 'prompt': 'CPU', 'robot_ids': [r1,r2], 'allowed_tools': ['cpu.sample']}).json()['id']
    now = stamp()
    with p.store.tx():
        for i in range(510):
            record(p.store, 'results', str(i), allowed, r1, now)
        record(p.store, 'results', 'shared-1', multi, r1, now)
        for i in range(12):
            record(p.store, 'results', f'shared-2-{i}', multi, r2, now)
    preview = web.get(f'/api/tasks/{multi}/results', params={'robot_id': r1,'limit': 5}).json()
    assert [r['id'] for r in preview] == ['shared-1']
    web.post('/api/users', json={'username': 'view', 'password': 'test-password-1234', 'groups': ['pilot'], 'role': 'viewer'}).raise_for_status()
    web.post('/api/logout', json={}).raise_for_status()
    web.post('/api/login', json={'username': 'view', 'password': 'test-password-1234'}).raise_for_status()
    assert web.get('/api/history/results:shared-1').status_code == 404
    assert web.get('/api/history', params={'task_id': multi}).status_code == 404
    page = web.get('/api/history', params={'limit': 100}).json()
    keys = [r['key'] for r in page['items']]
    record(p.store, 'results', 'arrived-later', allowed, r1, stamp())
    while page['next_cursor']:
        page = web.get('/api/history', params={'limit': 100, 'before': page['next_cursor']}).json()
        keys.extend(r['key'] for r in page['items'])
    assert len(keys) == len(set(keys)) and len([k for k in keys if k.startswith('results:')]) == 510
    assert 'results:0' in keys and not any('shared' in k for k in keys)


def test_first_chat_retries_share_snapshot_and_private_tool_history(agents):
    web, first, second, headers, p, hub, _, decisions = agents
    gate = Barrier(2)
    def start(_):
        gate.wait(timeout=5)
        return send(web, '@All check CPU', request_id='first-call').json()
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(start, range(2)))
    assert replies[0]['conversation_id'] == replies[1]['conversation_id']
    assert len(p.store.all('agent_runs')) == 2
    assert send(web, '@All another request', request_id='first-call').status_code == 409
    run = next(r for r in replies[0]['runs'] if r['robot_id'] == first['robot_id'])
    decisions.append({'action': 'tool', 'tool': 'cpu.sample', 'parameters': {}})
    hub.advance(run['id'])
    cmd = p.store.get('agent_runs', run['id'])['command_id']
    web.post(f'/agent/commands/{cmd}/claim', headers=headers, json={}).raise_for_status()
    web.post(f'/agent/commands/{cmd}/result', headers=headers, json={'outcome': 'success','data': {'value':28}}).raise_for_status()
    path = f'/api/history/agent_commands:{cmd}'
    item = web.get(path).json()
    assert item['status'] == 'success' and item['detail']['tool'] == 'cpu.sample'
    assert item['detail']['claimed_at'] and item['detail']['completed_at'] and 'result' not in item['detail']
    decisions.append({'action':'final', 'reply':'28%'})
    hub.advance(run['id'])
    web.post('/api/users', json={'username':'peer','password':'test-password-1234','groups':['pilot'],'role':'owner'}).raise_for_status()
    web.post('/api/logout', json={}).raise_for_status()
    web.post('/api/login', json={'username':'peer','password':'test-password-1234'}).raise_for_status()
    assert web.get(path).status_code == 404 and not web.get('/api/history').json()['items']
    old = (utcnow()-timedelta(days=31)).isoformat()
    command = p.store.get('agent_commands', cmd); command['completed_at'] = old
    row = p.store.get('agent_runs', run['id']); row['expires_at'] = old
    p.store.put('agent_commands', cmd, command); p.store.put('agent_runs', row['id'], row)
    p.operations.last_prune = None
    p.operations.sweep()
    assert 'result' not in p.store.get('agent_commands', cmd)
    saved = p.store.get('agent_runs', run['id'])
    assert 'data' not in saved['steps'][0] and saved['reply'] == '28%'
    assert web.post(f'/agent/commands/{cmd}/result', headers=headers, json={'outcome':'success','data': {'value':28}}).json()['duplicate']


def test_task_retry_disabled_rule_and_linux_preflight(env):
    web, robot, headers, app = env
    p = app.state.platform
    request = {'title':'sample','prompt':'CPU','robot_ids':[robot['robot_id']], 'allowed_tools':['cpu.sample'],'request_id':'form'}
    t = web.post('/api/tasks', json=request).json()
    assert web.post('/api/tasks', json=request).json()['id'] == t['id']
    assert web.post('/api/tasks', json=request | {'title':'different'}).status_code == 409
    rule = register(web, headers, t['assignments'][0]['id']).json()['trigger_id']
    web.post(f'/api/triggers/{rule}/control', json={'action':'stop'}).raise_for_status()
    web.post(f"/api/tasks/{t['id']}/control", json={'action':'pause'}).raise_for_status()
    assert p.store.get('triggers', rule)['desired_state'] == 'DISABLED'
    r = p.store.get('robots',robot['robot_id'])
    r['capabilities'] = {'os_family':'linux','reboot_available':True,'auto_login_once_supported':False}
    p.store.put('robots',r['id'],r)
    reply = web.post(f"/api/robots/{r['id']}/reboot", json={'reason':'simulation','auto_login_once':True})
    assert reply.status_code == 409 and not p.store.all('reboots')


def test_historical_assignments_cannot_evict_live_work_or_overflow_snapshot(env):
    web, robot, headers, app = env
    p = app.state.platform
    t = task(web, robot)
    a = t['assignments'][0]
    with p.store.tx() as c:
        for i in range(1100):
            id = f'old-{i}'
            p.store.put('assignments', id, a | {'id': id, 'desired_state': 'STOPPED', 'status': 'STOPPED'}, c)
    assert [s['id'] for s in snapshot(web, headers)['assignments']] == [a['id']]
    with p.store.tx() as c:
        for i in range(199):
            id = f'live-{i}'
            p.store.put('assignments', id, a | {'id':id}, c)
    request = {'title':'new','prompt':'CPU','robot_ids':[robot['robot_id']], 'allowed_tools':['cpu.sample']}
    assert web.post('/api/tasks', json=request).status_code == 409
    reply = snapshot(web, headers)
    assert len(reply['assignments']) == 200 and any(s['id'] == a['id'] for s in reply['assignments'])


def test_expired_login_configuration_cannot_reactivate_an_operation_between_sweeps(env):
    from test_reboot_login import enable, make_login
    web, robot, _, app = env
    enable(app, robot)
    command = make_login(web, robot); id = command['operation_id']
    store = app.state.platform.store
    row = store.get('reboots', id); row['expires_at'] = (utcnow() - timedelta(seconds=1)).isoformat()
    store.put('reboots', id, row)
    assert web.post(f'/api/reboots/{id}/login', json={'username':'test','password':'test-only'}).status_code == 409
    assert store.get('reboot_secrets', id) is None and store.get('reboots', id)['status'] != 'PREPARING'
