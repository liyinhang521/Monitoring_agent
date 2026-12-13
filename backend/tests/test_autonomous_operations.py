from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from platform_api.store import stamp, utcnow
from test_platform import env, task, register


@pytest.fixture
def operations(env):
    web, robot, headers, app = env
    p = app.state.platform
    p.operations.stop()
    p.agent_hub.schedule = lambda id: None
    return web, robot, headers, p


def mail(web, **extra):
    body = {'model_base_url': '', 'model_name': '', 'mail_enabled': True,
            'smtp_host': 'smtp.example.test', 'smtp_port': 587, 'smtp_security': 'starttls',
            'mail_from': 'robot@example.test', 'mail_recipients': ['leader@example.test'],
            'smtp_username': 'robot', 'smtp_password': 'test-only-password'} | extra
    response = web.put('/api/settings', json=body)
    assert response.status_code == 200, response.text
    return response.json()


def emit(web, headers, assignment, trigger, id, type, **data):
    payload = {'event_id': id, 'assignment_id': assignment['id'], 'trigger_id': trigger['trigger_id'],
               'type': type, 'data': {'revision': trigger['revision'], 'control_seq': trigger['control_seq']} | data}
    if type == 'execution_result':
        payload['occurrence_id'] = id
    response = web.post('/agent/events', headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_offline_detection_deduplicates_and_reports_recovery(operations):
    web, robot, headers, p = operations
    mail(web)
    with p.store.tx() as c:
        row = p.store.get('robots', robot['robot_id'], c)
        row['last_seen'] = (utcnow() - timedelta(minutes=5)).isoformat()
        p.store.put('robots', row['id'], row, c)
    p.operations.sweep(); p.operations.sweep()
    alerts = web.get('/api/alerts').json()
    assert len(alerts) == 1 and alerts[0]['status'] == 'OPEN'
    assert len(p.store.all('notifications')) == 1
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot', 'service_instance_id': 'service'})
    p.operations.sweep()
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'
    assert {row['phase'] for row in p.store.all('notifications')} == {'opened', 'recovered'}


def test_stalled_interval_is_detected_but_daily_and_paused_tasks_are_not(operations):
    web, robot, headers, p = operations
    t = task(web, robot)
    a = t['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    with p.store.tx() as c:
        row = p.store.get('assignments', a['id'], c)
        row['created_at'] = (utcnow() - timedelta(minutes=10)).isoformat()
        p.store.put('assignments', row['id'], row, c)
    p.operations.sweep()
    assert any(a['type'] == 'task_stalled' for a in web.get('/api/alerts').json())
    emit(web, headers, a, trigger, 'alive-result', 'execution_result', outcome='success', tool_results=[])
    p.operations.sweep()
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'
    web.post(f"/api/tasks/{t['id']}/control", json={'action': 'pause'})
    p.operations.sweep(utcnow() + timedelta(hours=3))
    assert not any(a['type'] == 'task_stalled' and a['status'] == 'OPEN' for a in web.get('/api/alerts').json())
    with p.store.tx() as c:
        row = p.store.get('assignments', a['id'], c); row['desired_state'] = 'RUNNING'
        p.store.put('assignments', row['id'], row, c)
        definition = p.store.get('triggers', trigger['trigger_id'], c)
        definition['definition']['type'] = 'daily'
        p.store.put('triggers', definition['id'], definition, c)
        p.store.delete('assignment_health', a['id'], c)
    p.operations.sweep()
    assert not any(a['type'] == 'task_stalled' and a['status'] == 'OPEN' for a in web.get('/api/alerts').json())


def test_repair_requires_current_version_and_three_real_observations(operations):
    web, robot, headers, p = operations
    mail(web)
    a = task(web, robot)['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    emit(web, headers, a, trigger, 'fault', 'trigger_error', reason='controlled failure')
    start = utcnow() - timedelta(seconds=40)
    for i in range(2):
        emit(web, headers, a, trigger, f'observe-{i}', 'execution_result', outcome='success',
             started_at=(start + timedelta(seconds=15 * i)).isoformat(), finished_at=(start + timedelta(seconds=15 * i + 1)).isoformat(),
             execution_phase='repair_observation', tool_results=[{'tool': 'cpu.sample', 'data': {'value': 28}}])
    emit(web, headers, a, trigger, 'premature', 'repair_completed')
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    emit(web, headers, a, trigger, 'observe-2', 'execution_result', outcome='success',
         started_at=(start + timedelta(seconds=30)).isoformat(), finished_at=(start + timedelta(seconds=31)).isoformat(),
         execution_phase='repair_observation', tool_results=[{'tool': 'cpu.sample', 'data': {'value': 28}}])
    emit(web, headers, a, trigger, 'old-version', 'repair_completed', revision=0)
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    emit(web, headers, a, trigger, 'verified', 'repair_completed')
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'
    assert len(p.store.all('notifications')) == 2
    emit(web, headers, a, trigger, 'new-fault', 'trigger_error', reason='New incident')
    emit(web, headers, a, trigger, 'old-observations', 'repair_completed')
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    assert len(p.store.all('notifications')) == 3


def test_task_failure_and_repair_report_once_to_original_conversation(operations):
    web, robot, headers, p = operations
    mail(web)
    t = task(web, robot); a = t['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    with p.store.tx() as c:
        p.store.put('conversations', 'origin', {'id': 'origin', 'messages': [], 'updated_at': stamp()}, c)
        p.store.put('agent_runs', 'origin-run', {'id': 'origin-run', 'conversation_id': 'origin', 'status': 'COMPLETED'}, c)
        row = p.store.get('tasks', t['id'], c); row['origin_run_id'] = 'origin-run'
        p.store.put('tasks', row['id'], row, c)
    emit(web, headers, a, trigger, 'state-first', 'task_state', status='REPAIRING', reason='Repair starts')
    emit(web, headers, a, trigger, 'execution-second', 'trigger_error', reason='Fault details')
    emit(web, headers, a, trigger, 'state-again', 'task_state', status='REPAIRING', reason='Repair continues')
    assert len(web.get('/api/alerts').json()) == 1
    assert len(p.store.all('notifications')) == 1
    emit(web, headers, a, trigger, 'recovered', 'execution_result', outcome='success', tool_results=[])
    row = p.store.get('conversations', 'origin')
    assert len(row['messages']) == 3
    assert {m['report_id'].rsplit(':', 1)[-1] for m in row['messages']} == {'opened', 'repairing', 'recovered'}
    assert all(m['robot_name'] == 'TEST' for m in row['messages'])
    assert len(p.store.all('notifications')) == 2


def test_late_old_control_results_do_not_reopen_incidents(operations):
    web, robot, headers, p = operations
    a = task(web, robot)['assignments'][0]
    trigger = register(web, headers, a['id']).json()
    emit(web, headers, a, trigger, 'late-fault', 'trigger_error', control_seq=trigger['control_seq'] - 1, reason='Old control result')
    emit(web, headers, a, trigger, 'late-result', 'execution_result', control_seq=trigger['control_seq'] - 1, outcome='error')
    assert web.get('/api/alerts').json() == []
    assert p.store.get('assignment_health', a['id']) is None


def test_mail_restart_preserves_unknown_outcomes_without_resending(operations, monkeypatch):
    web, robot, headers, p = operations
    mail(web)
    with p.store.tx() as c:
        p.operations.open_alert('restart-mail', robot['robot_id'], 'Test incident', 'Test reason', c)
        row = p.store.all('notifications', c)[0]
        row['status'] = 'SENDING'
        p.store.put('notifications', row['id'], row, c)
    monkeypatch.setattr(p.operations, 'run', lambda: None)
    p.operations.start(); p.operations.stop()
    assert p.store.all('notifications')[0]['status'] == 'OUTCOME_UNKNOWN'
    assert not p.operations.deliver_one()


def test_partial_smtp_delivery_retries_only_refused_recipients(operations, monkeypatch):
    web, robot, headers, p = operations
    mail(web, mail_recipients=['first@example.test', 'second@example.test'])
    calls = []
    class SMTP:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def starttls(self, **kwargs): pass
        def login(self, *args): pass
        def send_message(self, message, **kwargs):
            calls.append(kwargs['to_addrs'].copy())
            return {'second@example.test': (450, b'temporary')} if len(calls) == 1 else {}
    monkeypatch.setattr('platform_api.operations.smtplib.SMTP', SMTP)
    with p.store.tx() as c:
        p.operations.open_alert('partial-mail', robot['robot_id'], 'Test incident', 'Test reason', c)
    p.operations.deliver_one(); p.operations.deliver_one(utcnow() + timedelta(minutes=2))
    assert calls == [['first@example.test', 'second@example.test'], ['second@example.test']]
    assert p.store.all('notifications')[0]['status'] == 'SENT'


def test_service_state_alert_recovers_from_service_evidence(operations):
    web, robot, headers, p = operations
    t = web.post('/api/tasks', json={'title': 'Service', 'prompt': 'Monitor service', 'plan_mode': 'template',
                                  'template': 'service', 'robot_ids': [robot['robot_id']], 'allowed_tools': ['service.status']}).json()
    a = t['assignments'][0]
    d = {'name': 'Spooler stopped', 'type': 'service_state', 'service_name': 'Spooler', 'target_status': 'stopped',
         'script': {'version': 1, 'steps': [{'tool': 'service.status', 'parameters': {'service_name': 'Spooler'}}]}}
    trigger = register(web, headers, a['id'], d=d).json()
    emit(web, headers, a, trigger, 'service-stopped', 'trigger_fired', fired_at=stamp())
    assert web.get('/api/alerts').json()[0]['type'] == 'service_stopped'
    emit(web, headers, a, trigger, 'service-running', 'execution_result', outcome='success',
         tool_results=[{'tool': 'service.status', 'data': {'service_name': 'Spooler', 'status': 'Running'}}])
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'


def test_acknowledgement_does_not_claim_recovery(operations):
    web, robot, headers, p = operations
    a = task(web, robot)['assignments'][0]; trigger = register(web, headers, a['id']).json()
    emit(web, headers, a, trigger, 'fault', 'trigger_error', reason='controlled failure')
    alert = web.get('/api/alerts').json()[0]
    response = web.post('/api/alerts/' + alert['id'] + '/ack', json={}).json()
    assert response['acknowledged'] and response['status'] == 'OPEN'
    assert web.get('/api/overview').json()['alerts'] == 1


def test_alert_deletion_requires_acknowledgement_or_recovery(operations):
    web, robot, headers, p = operations
    a = task(web, robot)['assignments'][0]; trigger = register(web, headers, a['id']).json()
    emit(web, headers, a, trigger, 'fault', 'trigger_error', reason='controlled failure')
    alert = web.get('/api/alerts').json()[0]
    assert web.request('DELETE', '/api/alerts/' + alert['id'], json={}).status_code == 409
    web.post('/api/alerts/' + alert['id'] + '/ack', json={})
    assert web.request('DELETE', '/api/alerts/' + alert['id'], json={}).json() == {'id': alert['id'], 'deleted': True}
    assert web.get('/api/alerts').json() == []
    assert any(e['type'] == 'alert_deleted' and e.get('robot_id') == robot['robot_id'] for e in p.store.all('events'))


def test_recovered_alert_can_be_deleted_without_manual_acknowledgement(operations):
    web, robot, headers, p = operations
    with p.store.tx() as c:
        p.store.put('alerts', 'recovered-1', {'id': 'recovered-1', 'type': 'task_stalled', 'status': 'RESOLVED', 'robot_id': robot['robot_id'], 'title': '已恢复', 'created_at': stamp()}, c)
    assert web.request('DELETE', '/api/alerts/recovered-1', json={}).status_code == 200
    assert web.get('/api/alerts').json() == []


def test_service_recovery_transition_checks_identity_and_freshness(operations):
    web, robot, headers, p = operations
    t = web.post('/api/tasks', json={'title': 'Service', 'prompt': 'Monitor service', 'plan_mode': 'template', 'template': 'service', 'robot_ids': [robot['robot_id']], 'allowed_tools': ['service.status']}).json()
    a = t['assignments'][0]
    d = {'name': 'Spooler stopped', 'type': 'service_state', 'service_name': 'Spooler', 'target_status': 'stopped', 'script': {'version': 1, 'steps': [{'tool': 'service.status', 'parameters': {'service_name': 'Spooler'}}]}}
    trigger = register(web, headers, a['id'], d=d).json()
    emit(web, headers, a, trigger, 'stop', 'trigger_fired', fired_at=stamp())
    emit(web, headers, a, trigger, 'wrong-service', 'trigger_recovered', collected_at=stamp(), service_name='Other', status='Running')
    emit(web, headers, a, trigger, 'stale-service', 'trigger_recovered', collected_at=(utcnow() - timedelta(minutes=5)).isoformat(), service_name='Spooler', status='Running')
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    emit(web, headers, a, trigger, 'running', 'trigger_recovered', collected_at=stamp(), service_name='Spooler', status='Running')
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'


def test_dependency_alert_resolves_only_after_source_task_success(operations):
    web, robot, headers, p = operations
    source = task(web, robot)['assignments'][0]
    source_trigger = register(web, headers, source['id']).json()
    target = task(web, robot)['assignments'][0]
    d = {'name': 'Source failed', 'type': 'task_result', 'source_assignment_id': source['id'], 'outcome': 'error', 'script': {'version': 1, 'steps': [{'tool': 'cpu.sample', 'parameters': {}}]}}
    target_trigger = register(web, headers, target['id'], did='10000000-0000-0000-0000-000000000002', d=d).json()
    emit(web, headers, target, target_trigger, 'source-failed', 'trigger_fired', fired_at=stamp())
    emit(web, headers, target, target_trigger, 'target-success', 'execution_result', outcome='success')
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    emit(web, headers, source, source_trigger, 'source-success', 'execution_result', outcome='success')
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'


def test_mail_configuration_is_encrypted_and_survives_model_only_save(operations):
    web, robot, headers, p = operations
    response = mail(web)
    assert response['smtp_password_configured']
    assert 'test-only-password' not in json.dumps(response)
    assert 'test-only-password' not in json.dumps(p.settings())
    encrypted = p.settings()['smtp_password_encrypted']
    assert web.put('/api/settings', json={'model_base_url': '', 'model_name': ''}).status_code == 200
    assert p.settings()['mail_enabled'] and p.settings()['smtp_password_encrypted'] == encrypted
    assert web.put('/api/settings', json={'model_base_url': '', 'model_name': '', 'mail_recipients': ['a@example.test\r\nBcc: other@example.test']}).status_code == 422


def test_smtp_delivery_and_bounded_retry(operations, monkeypatch):
    web, robot, headers, p = operations
    mail(web)
    calls = []
    class SMTP:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def starttls(self, **kwargs): pass
        def login(self, *args): pass
        def send_message(self, message, **kwargs): calls.append(message); return {}
    monkeypatch.setattr('platform_api.operations.smtplib.SMTP', SMTP)
    with p.store.tx() as c:
        p.operations.open_alert('mail-test', robot['robot_id'], 'Test incident', 'Test reason', c)
    assert p.operations.deliver_one()
    assert len(calls) == 1 and p.store.all('notifications')[0]['status'] == 'SENT'
    assert not p.operations.deliver_one()
    with p.store.tx() as c:
        p.operations.resolve('mail-test', 'Recovered', c)
    monkeypatch.setattr(SMTP, 'send_message', lambda *a, **k: (_ for _ in ()).throw(OSError('test secret must not appear')))
    now = utcnow()
    for i in range(3):
        assert p.operations.deliver_one(now + timedelta(hours=i))
    failed = next(r for r in p.store.all('notifications') if r['phase'] == 'recovered')
    assert failed['status'] == 'FAILED' and failed['attempts'] == 3
    assert failed['error'] == 'OSError'
    assert web.post('/api/notifications/' + failed['id'] + '/retry', json={}).status_code == 200


def test_chat_blocker_enters_approval_and_retry_keeps_original_scope(operations):
    web, robot, headers, p = operations
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot', 'service_instance_id': 'service', 'capabilities': {'agent_loop_supported': True, 'tools': ['cpu.sample']}})
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test'})
    decisions = [{'action': 'blocked', 'reply': 'Need central handling'}, {'action': 'final', 'reply': 'Task completed'}]
    p.agent_hub.planner = lambda: SimpleNamespace(gateway=lambda *args, **kwargs: json.dumps(decisions.pop(0)))
    reply = web.post('/api/chat', json={'target': 'leader', 'message': '@test Check CPU', 'agent_mode': True}).json()
    id = reply['runs'][0]['id']; p.agent_hub.advance(id)
    approval = web.get('/api/approvals').json()[0]
    before = p.store.get('agent_runs', id)['profile']
    assert approval['kind'] == 'agent_run'
    assert web.post('/api/approvals/' + approval['id'] + '/decision', json={'decision': 'approve'}).status_code == 200
    assert p.store.get('agent_runs', id)['profile'] == before
    p.agent_hub.advance(id)
    assert p.store.get('agent_runs', id)['status'] == 'COMPLETED'
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'
    assert web.post('/api/approvals/' + approval['id'] + '/decision', json={'decision': 'approve'}).status_code == 409


def test_chat_approval_rechecks_policy_and_rejection_closes_without_recovery(operations):
    web, robot, headers, p = operations
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot', 'service_instance_id': 'service', 'capabilities': {'agent_loop_supported': True, 'tools': ['cpu.sample']}})
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test'})
    p.agent_hub.planner = lambda: SimpleNamespace(gateway=lambda *args, **kwargs: json.dumps({'action': 'blocked', 'reply': 'Need handling'}))
    reply = web.post('/api/chat', json={'target': 'leader', 'message': '@test Check CPU', 'agent_mode': True}).json()
    id = reply['runs'][0]['id']; p.agent_hub.advance(id)
    approval = web.get('/api/approvals').json()[0]
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test', 'central_instruction': 'Changed central scope'})
    assert web.post('/api/approvals/' + approval['id'] + '/decision', json={'decision': 'approve'}).status_code == 409
    assert p.store.get('agent_runs', id)['status'] == 'NEEDS_CENTRAL_ACTION'
    assert web.post('/api/approvals/' + approval['id'] + '/decision', json={'decision': 'reject'}).status_code == 200
    assert p.store.get('agent_runs', id)['status'] == 'CANCELLED'
    assert web.get('/api/alerts').json()[0]['status'] == 'CLOSED'


def test_viewer_cannot_read_or_retry_mail_notifications(operations):
    web, robot, headers, p = operations
    assert web.post('/api/users', json={'username': 'mail-viewer', 'password': 'test-viewer-password-1234', 'role': 'viewer', 'groups': ['pilot']}).status_code == 200
    web.post('/api/logout', json={})
    assert web.post('/api/login', json={'username': 'mail-viewer', 'password': 'test-viewer-password-1234'}).status_code == 200
    assert web.get('/api/notifications').status_code == 403
    assert web.post('/api/notifications/unknown/retry', json={}).status_code == 403
