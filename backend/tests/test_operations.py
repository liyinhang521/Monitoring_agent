import base64
import json
from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException

from platform_api.models import Heartbeat, PlanRequest
from platform_api.planner import Planner
from platform_api.store import utcnow
from test_platform import env, task, register


def test_revoke_wins_over_already_authenticated_heartbeat(env):
    web, robot, headers, app = env
    platform = app.state.platform
    stale = platform.store.get('robots', robot['robot_id'])
    web.post(f"/api/robots/{robot['robot_id']}/revoke", json={})
    with pytest.raises(HTTPException) as rejected:
        platform.heartbeat(stale, Heartbeat(boot_id='a', service_instance_id='a'))
    assert rejected.value.status_code == 403


def test_preparing_reboot_cancelled_and_not_redispatched(env):
    web, robot, headers, app = env
    created = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'Isolated API test; no real robot'}).json()
    operation_id = created['operation_id']
    assert web.post(f'/api/reboots/{operation_id}/cancel', json={}).status_code == 200
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'a', 'service_instance_id': 'a'}).json()
    assert json.loads(base64.b64decode(heartbeat['payload']))['commands'] == []
    assert web.get('/api/reboots').json()[0]['status'] == 'CANCELLED'


def test_reboot_intent_dedup_and_new_boot_required(env):
    web, robot, headers, app = env
    platform = app.state.platform
    op = platform.create_reboot(robot['robot_id'], 'Test only', 'human:test', 'occurrence-test')
    assert platform.create_reboot(robot['robot_id'], 'Retry', 'human:test', 'occurrence-test')['operation_id'] == op['operation_id']
    event = {'event_id': 'verification-without-boot', 'type': 'reboot_state', 'data': {'operation_id': op['operation_id'], 'device_control_seq': op['device_control_seq'], 'status': 'VERIFIED'}}
    assert web.post('/agent/events', headers=headers, json=event).status_code == 400
    assert platform.store.get('reboots', op['operation_id'])['status'] == 'PREPARING'


def test_expired_task_cannot_receive_execution_lease(env):
    web, robot, headers, app = env
    created = task(web, robot)
    platform = app.state.platform
    assignment = created['assignments'][0]
    assignment['valid_until'] = (utcnow() - timedelta(seconds=1)).isoformat()
    platform.store.put('assignments', assignment['id'], assignment)
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'a', 'service_instance_id': 'a'}).json()
    payload = json.loads(base64.b64decode(heartbeat['payload']))
    assert payload['assignments'][0]['desired_state'] == 'STOPPED'
    assert register(web, headers, assignment['id']).status_code == 409


def test_transport_errors_exhaust_persisted_budget_and_surface_centrally(env):
    web, robot, headers, app = env
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test'})
    assignment_id = task(web, robot)['assignments'][0]['id']
    planner = Planner(app.state.platform)
    calls = []
    def unavailable(*args, **kwargs):
        calls.append(1)
        raise httpx.ConnectError('Isolated fixture connection failure')
    planner.gateway = unavailable
    with pytest.raises(HTTPException) as rejected:
        planner.plan(robot['robot_id'], PlanRequest(assignment_id=assignment_id))
    assert rejected.value.status_code == 409
    assert len(calls) == 3
    assert app.state.platform.store.get('assignments', assignment_id)['status'] == 'NEEDS_CENTRAL_ACTION'


def test_exhausted_repair_request_persists_central_state(env):
    web, robot, headers, app = env
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test'})
    assignment = task(web, robot)['assignments'][0]
    assignment['repair_count'] = 3
    app.state.platform.store.put('assignments', assignment['id'], assignment)
    planner = Planner(app.state.platform)
    with pytest.raises(HTTPException):
        planner.plan(robot['robot_id'], PlanRequest(assignment_id=assignment['id'], error='runtime failure'))
    assert app.state.platform.store.get('assignments', assignment['id'])['status'] == 'NEEDS_CENTRAL_ACTION'


def test_rejected_assignment_cannot_be_revived_by_parent_controls(env):
    web, robot, headers, app = env
    created = task(web, robot)
    assignment = created['assignments'][0]
    register(web, headers, assignment['id'])
    platform = app.state.platform
    with platform.store.tx() as connection:
        platform._approval(assignment, 'Cannot execute within current authorization', connection)
    assert web.post(f"/api/approvals/{assignment['id']}/decision", json={'decision': 'reject'}).status_code == 200
    web.post(f"/api/tasks/{created['id']}/control", json={'action': 'pause'})
    web.post(f"/api/tasks/{created['id']}/control", json={'action': 'resume'})
    assert platform.store.get('assignments', assignment['id'])['desired_state'] == 'STOPPED'
    assert web.get('/api/triggers').json()[0]['desired_state'] == 'DISABLED'


def test_matching_stop_ack_is_visible_and_old_run_report_rejected(env):
    web, robot, headers, app = env
    created = task(web, robot)
    assignment = created['assignments'][0]
    web.post(f"/api/tasks/{created['id']}/control", json={'action': 'stop'})
    body = {'event_id': 'real-stop-ack', 'assignment_id': assignment['id'], 'type': 'task_state', 'data': {'control_seq': 2, 'status': 'STOPPED'}}
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    body['event_id'] = 'old-run-report'
    body['data']['status'] = 'RUNNING'
    web.post('/agent/events', headers=headers, json=body)
    assert app.state.platform.store.get('assignments', assignment['id'])['status'] == 'STOPPED'


def test_dispatched_reboot_cannot_be_reported_cancelled(env):
    web, robot, headers, app = env
    operation = web.post(f"/api/robots/{robot['robot_id']}/reboot", json={'reason': 'Isolated API only'}).json()
    web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'a', 'service_instance_id': 'a'})
    assert web.post(f"/api/reboots/{operation['operation_id']}/cancel", json={}).status_code == 409
    assert app.state.platform.store.get('reboots', operation['operation_id'])['status'] == 'PREPARING'


def test_unconfigured_model_test_does_not_initialize_planner(env):
    web, robot, headers, app = env
    response = web.post('/api/settings/test-model', json={})
    assert response.status_code == 200
    assert response.json()['ok'] is False
    assert app.state.platform.planner is None


def test_repair_observation_does_not_release_downstream_task(env):
    web, robot, headers, app = env
    source = task(web, robot)
    assignment_id = source['assignments'][0]['id']
    trigger = register(web, headers, assignment_id).json()
    child = web.post('/api/tasks', json={'title': 'Dependent task', 'prompt': 'Wait for accepted normal evidence', 'robot_ids': [robot['robot_id']], 'allowed_tools': ['cpu.sample'], 'depends_on_task_id': source['id']}).json()
    body = {'event_id': 'observation-result', 'assignment_id': assignment_id, 'trigger_id': trigger['trigger_id'], 'occurrence_id': 'trial-occurrence', 'type': 'execution_result', 'data': {'outcome': 'success', 'execution_phase': 'repair_observation', 'tool_results': [{'tool': 'cpu.sample', 'data': {'value': 10, 'unit': '%'}}]}}
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'a', 'service_instance_id': 'a'}).json()
    payload = json.loads(base64.b64decode(heartbeat['payload']))
    dependent = next(a for a in payload['assignments'] if a['task_id'] == child['id'])
    assert dependent['desired_state'] == 'PAUSED'


def test_cpu_threshold_alert_coalesces_and_resolves_from_fresh_evidence(env):
    web, robot, headers, app = env
    created = task(web, robot)
    definition = {'name': 'Authorized CPU condition', 'type': 'condition', 'metric': 'cpu', 'threshold': 80, 'recovery_threshold': 60, 'duration_seconds': 5, 'script': {'version': 1, 'steps': [{'tool': 'cpu.sample', 'parameters': {'window_seconds': 1}}]}}
    trigger = register(web, headers, created['assignments'][0]['id'], d=definition).json()
    body = {'event_id': 'threshold-enter', 'assignment_id': created['assignments'][0]['id'], 'trigger_id': trigger['trigger_id'], 'type': 'trigger_fired', 'data': {'revision': 1, 'control_seq': 1, 'fired_at': utcnow().isoformat()}}
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    web.post('/agent/events', headers=headers, json=body)
    alerts = web.get('/api/alerts').json()
    assert len(alerts) == 1 and alerts[0]['status'] == 'OPEN' and alerts[0]['count'] == 1
    body.update(event_id='threshold-recovery', type='trigger_recovered', data={'revision': 1, 'control_seq': 1, 'collected_at': utcnow().isoformat(), 'value': 50})
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'


def test_cpu_repair_observation_cannot_open_or_resolve_live_alert(env):
    web, robot, headers, app = env
    created = task(web, robot)
    definition = {'name': 'CPU observation gate', 'type': 'condition', 'metric': 'cpu', 'threshold': 80, 'recovery_threshold': 60, 'duration_seconds': 5, 'script': {'version': 1, 'steps': [{'tool': 'cpu.sample', 'parameters': {'window_seconds': 1}}]}}
    trigger = register(web, headers, created['assignments'][0]['id'], d=definition).json()
    body = {'event_id': 'observed-fire', 'assignment_id': created['assignments'][0]['id'], 'trigger_id': trigger['trigger_id'], 'type': 'trigger_fired', 'data': {'revision': 1, 'control_seq': 1, 'fired_at': utcnow().isoformat(), 'execution_phase': 'repair_observation'}}
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    assert web.get('/api/alerts').json() == []
    body['event_id'] = 'normal-fire'
    body['data']['execution_phase'] = 'normal'
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    body.update(event_id='observed-recovery', type='trigger_recovered', data={'revision': 1, 'control_seq': 1, 'collected_at': utcnow().isoformat(), 'value': 50, 'execution_phase': 'repair_observation'})
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    assert web.get('/api/alerts').json()[0]['status'] == 'OPEN'
    body['event_id'] = 'normal-recovery'
    body['data']['execution_phase'] = 'normal'
    assert web.post('/agent/events', headers=headers, json=body).status_code == 200
    assert web.get('/api/alerts').json()[0]['status'] == 'RESOLVED'
