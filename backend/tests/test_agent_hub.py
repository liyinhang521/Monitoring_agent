import base64
from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from platform_api.models import AgentToolResult
from platform_api.store import stamp, utcnow
from test_platform import env


@pytest.fixture
def agents(env, monkeypatch):
    web, first, headers, app = env
    p = app.state.platform
    hub = p.agent_hub
    monkeypatch.setattr(hub, 'schedule', lambda id: None)
    caps = {'agent_loop_supported': True, 'tools': ['cpu.sample', 'process.list', 'service.status', 'file.inventory', 'log.tail']}
    assert web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot', 'service_instance_id': 'service', 'capabilities': caps}).status_code == 200
    assert web.put(f"/api/robots/{first['robot_id']}/profile", json={'alias': 'ops', 'role': '运维'}).status_code == 200
    code = web.post('/api/enrollment-tokens', json={'group_name': 'pilot'}).json()['token']
    second = web.post('/agent/enroll', json={'enrollment_token': code, 'name': 'Second robot', 'hostname': 'SECOND', 'os_version': 'test', 'agent_version': '0.2.0', 'capabilities': caps}).json()
    assert web.put(f"/api/robots/{second['robot_id']}/profile", json={'alias': 'files', 'role': '文件助手'}).status_code == 200
    assert web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test-agent', 'central_instruction': '只按中台授权处理'}).status_code == 200
    calls, decisions = [], []
    def gateway(messages, structured=True):
        calls.append(messages)
        return json.dumps(decisions.pop(0), ensure_ascii=False)
    monkeypatch.setattr(hub, 'planner', lambda: SimpleNamespace(gateway=gateway))
    return web, first, second, headers, p, hub, calls, decisions


def send(web, message, **extra):
    return web.post('/api/chat', json={'target': 'leader', 'message': message, 'agent_mode': True, **extra})


def run_for(web, reply, index=0):
    runs = web.get('/api/conversations/' + reply['conversation_id']).json()['runs']
    return next(r for r in runs if r['id'] == reply['runs'][index]['id'])


def test_empty_process_filter_dispatches_and_returns_real_process_evidence(agents):
    web, first, _, headers, p, hub, calls, decisions = agents
    assert web.put(f"/api/robots/{first['robot_id']}/profile", json={'alias': 'ops', 'share_model_data': True}).status_code == 200
    decisions += [
        {'action': 'tool', 'tool': 'process.list', 'parameters': {'limit': 500, 'name': ''}},
        {'action': 'final', 'reply': '本机正在运行 example-app，进程 ID 为 123。'},
    ]
    reply = send(web, '@ops 你电脑本地运行了什么程序').json()
    run_id = reply['runs'][0]['id']; hub.advance(run_id)
    command = p.store.get('agent_commands', p.store.get('agent_runs', run_id)['command_id'])
    assert command['step']['parameters'] == {'limit': 500}
    assert web.post(f"/agent/commands/{command['id']}/claim", headers=headers, json={}).status_code == 200
    assert web.post(f"/agent/commands/{command['id']}/result", headers=headers, json={
        'outcome': 'success', 'data': {'processes': [{'name': 'example-app', 'pid': 123}], 'collected_at': stamp()}
    }).status_code == 200
    hub.advance(run_id)
    assert run_for(web, reply)['status'] == 'COMPLETED'
    assert 'example-app' in json.dumps(calls[-1])
    assert len(p.store.all('agent_commands')) == 1


def test_unclaimed_validation_failure_is_reported_immediately_and_idempotently(agents):
    web, _, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {}})
    reply = send(web, '@ops 检查进程').json()
    run_id = reply['runs'][0]['id']; hub.advance(run_id)
    command_id = p.store.get('agent_runs', run_id)['command_id']
    body = {'outcome': 'error', 'data': {}, 'error': 'Missing or invalid name', 'failure_stage': 'validation'}
    response = web.post(f'/agent/commands/{command_id}/result', headers=headers, json=body)
    assert response.status_code == 200
    assert response.json()['accepted']
    run = run_for(web, reply)
    assert run['status'] == 'NEEDS_CENTRAL_ACTION'
    assert 'Missing or invalid name' in run['reply']
    assert '本次未执行' in run['reply']
    command = p.store.get('agent_commands', command_id)
    assert command['status'] == 'COMPLETED'
    assert 'claimed_at' not in command
    assert run['steps'][0]['failure_stage'] == 'validation'
    assert web.post(f'/agent/commands/{command_id}/result', headers=headers, json=body).json()['duplicate']
    hub.advance(run_id)
    assert len([row for row in p.store.all('alerts') if row.get('run_id') == run_id]) == 1
    assert len(p.store.all('agent_commands')) == 1


@pytest.mark.parametrize('body, expected', [
    ({'outcome': 'success', 'data': {'processes': []}}, 409),
    ({'outcome': 'error', 'data': {}, 'error': 'No result'}, 409),
    ({'outcome': 'success', 'data': {}, 'error': 'Rejected', 'failure_stage': 'validation'}, 422),
    ({'outcome': 'error', 'data': {'processes': []}, 'error': 'Rejected', 'failure_stage': 'validation'}, 422),
    ({'outcome': 'error', 'data': {}, 'failure_stage': 'validation'}, 422),
])
def test_unclaimed_command_cannot_report_execution_data(agents, body, expected):
    web, _, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {}})
    reply = send(web, '@ops 检查进程').json()
    run_id = reply['runs'][0]['id']; hub.advance(run_id)
    command_id = p.store.get('agent_runs', run_id)['command_id']
    assert web.post(f'/agent/commands/{command_id}/result', headers=headers, json=body).status_code == expected
    assert p.store.get('agent_commands', command_id)['status'] == 'PENDING'


def test_validation_rejection_cannot_cross_devices_or_replace_claimed_results(agents):
    web, _, second, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {}})
    reply = send(web, '@ops 检查进程').json()
    run_id = reply['runs'][0]['id']; hub.advance(run_id)
    command_id = p.store.get('agent_runs', run_id)['command_id']
    body = {'outcome': 'error', 'data': {}, 'error': 'Rejected', 'failure_stage': 'validation'}
    foreign = {'Authorization': 'Bearer ' + second['device_token']}
    assert web.post(f'/agent/commands/{command_id}/result', headers=foreign, json=body).status_code == 404
    assert web.post(f'/agent/commands/{command_id}/claim', headers=headers, json={}).status_code == 200
    assert web.post(f'/agent/commands/{command_id}/result', headers=headers, json=body).status_code == 409
    assert p.store.get('agent_commands', command_id)['status'] == 'CLAIMED'


def test_late_validation_rejection_does_not_reopen_cancelled_run(agents):
    web, _, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {}})
    reply = send(web, '@ops 检查进程').json()
    run_id = reply['runs'][0]['id']; hub.advance(run_id)
    command_id = p.store.get('agent_runs', run_id)['command_id']
    assert web.post(f'/api/agent-runs/{run_id}/cancel', json={}).status_code == 200
    body = {'outcome': 'error', 'data': {}, 'error': 'Rejected', 'failure_stage': 'validation'}
    assert web.post(f'/agent/commands/{command_id}/result', headers=headers, json=body).status_code == 200
    assert run_for(web, reply)['status'] == 'CANCELLED'


@pytest.mark.parametrize('status, expected', [('PENDING', '机器人未领取'), ('CLAIMED', '工具已领取')])
def test_tool_timeout_reports_actual_claim_stage(agents, status, expected):
    web, _, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {}})
    reply = send(web, '@ops 检查进程').json()
    run_id = reply['runs'][0]['id']; hub.advance(run_id)
    command_id = p.store.get('agent_runs', run_id)['command_id']
    if status == 'CLAIMED':
        assert web.post(f'/agent/commands/{command_id}/claim', headers=headers, json={}).status_code == 200
    command = p.store.get('agent_commands', command_id)
    command['expires_at'] = (utcnow() - timedelta(seconds=1)).isoformat()
    p.store.put('agent_commands', command_id, command)
    hub.advance(run_id)
    run = run_for(web, reply)
    assert run['status'] == 'NEEDS_CENTRAL_ACTION'
    assert expected in run['reply']
    assert len(p.store.all('agent_commands')) == 1


def test_mentions_route_and_unknown_does_not_create_partial_work(agents):
    web, first, second, _, p, _, _, _ = agents
    assert send(web, '@missing 检查').status_code == 400
    assert send(web, '@All @ops 检查').status_code == 400
    assert send(web, '@ops @missing 检查').status_code == 400
    assert p.store.all('agent_runs') == []
    reply = send(web, '@ops 检查').json()
    assert [r['robot_id'] for r in reply['runs']] == [first['robot_id']]
    reply = send(web, '@ALL 检查全部').json()
    assert {r['robot_id'] for r in reply['runs']} == {first['robot_id'], second['robot_id']}


def test_all_uses_snapshot_and_idempotency(agents):
    web, first, second, _, p, _, _, _ = agents
    reply = send(web, '@All 检查', request_id='unique').json()
    again = send(web, '@All 检查', request_id='unique', conversation_id=reply['conversation_id']).json()
    assert [r['id'] for r in again['runs']] == [r['id'] for r in reply['runs']]
    assert len(p.store.all('agent_runs')) == 2
    assert send(web, '@All 另一个任务', request_id='unique', conversation_id=reply['conversation_id']).status_code == 409
    assert send(web, '@ops 新任务', conversation_id=reply['conversation_id']).status_code == 409


def test_full_tool_feedback_loop_and_duplicate_result(agents):
    web, first, _, headers, p, hub, calls, decisions = agents
    decisions += [{'action': 'tool', 'tool': 'cpu.sample', 'parameters': {'window_seconds': 1}, 'reply': '采样 CPU'}, {'action': 'tool', 'tool': 'process.list', 'parameters': {'limit': 10}, 'reply': '继续检查进程'}, {'action': 'final', 'reply': 'CPU 使用率 28%，已检查进程。'}]
    reply = send(web, '@ops 检查电脑').json()
    id = reply['runs'][0]['id']
    hub.advance(id)
    for data in ({'value': 28, 'unit': '%', 'collected_at': stamp()}, {'processes': [{'name': 'private-process'}], 'collected_at': stamp()}):
        run = p.store.get('agent_runs', id)
        command = run['command_id']
        snapshot = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'boot', 'service_instance_id': 'service', 'capabilities': {'agent_loop_supported': True, 'tools': ['cpu.sample', 'process.list']}}).json()
        payload = json.loads(base64.b64decode(snapshot['payload']))
        assert payload['agent_commands'][0]['id'] == command
        assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 200
        assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 409
        result = web.post(f'/agent/commands/{command}/result', headers=headers, json={'outcome': 'success', 'data': data})
        assert result.json()['accepted']
        assert web.post(f'/agent/commands/{command}/result', headers=headers, json={'outcome': 'success', 'data': data}).json()['duplicate']
        hub.advance(id)
    run = run_for(web, reply)
    assert run['status'] == 'COMPLETED'
    assert len(run['steps']) == 2
    assert '28' in run['reply']
    assert 'private-process' not in json.dumps(calls, ensure_ascii=False)
    assert '28' in json.dumps(calls[-1], ensure_ascii=False)


@pytest.mark.parametrize('decision', [
    {'action': 'tool', 'tool': 'computer.reboot', 'parameters': {}, 'reply': '越权'},
    {'action': 'tool', 'tool': 'file.inventory', 'parameters': {'path': 'C:\\Secret'}, 'reply': '越权路径'},
    {'action': 'tool', 'tool': 'powershell', 'parameters': {'code': 'echo x'}, 'reply': '越权工具'},
    {'action': 'tool', 'tool': 'cpu.sample', 'parameters': {'window_seconds': 999}, 'reply': '越界资源'},
])
def test_model_cannot_expand_permissions(agents, decision):
    web, _, _, _, p, hub, _, decisions = agents
    decisions.append(decision)
    reply = send(web, '@ops 检查').json()
    hub.advance(reply['runs'][0]['id'])
    assert run_for(web, reply)['status'] == 'NEEDS_CENTRAL_ACTION'
    assert not p.store.all('agent_commands')


def test_profile_and_central_instruction_changes_invalidate_claim(agents):
    web, first, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'cpu.sample', 'parameters': {}, 'reply': '采样'})
    reply = send(web, '@ops 检查').json()
    id = reply['runs'][0]['id']; hub.advance(id)
    command = p.store.get('agent_runs', id)['command_id']
    assert web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'test', 'central_instruction': '暂停旧指令'}).status_code == 200
    assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 409
    hub.advance(id)
    assert run_for(web, reply)['status'] == 'NEEDS_CENTRAL_ACTION'
    assert web.put(f"/api/robots/{first['robot_id']}/profile", json={'alias': 'ops', 'instruction': '新指令'}).status_code == 200


def test_cancelled_model_turn_never_dispatches_and_results_do_not_reopen(agents):
    web, _, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'cpu.sample', 'parameters': {}, 'reply': '采样'})
    reply = send(web, '@ops 检查').json(); id = reply['runs'][0]['id']; hub.advance(id)
    command = p.store.get('agent_runs', id)['command_id']
    assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 200
    assert web.post(f'/api/agent-runs/{id}/cancel', json={}).status_code == 200
    assert web.post(f'/agent/commands/{command}/result', headers=headers, json={'outcome': 'success', 'data': {'value': 10}}).status_code == 200
    hub.advance(id)
    assert run_for(web, reply)['status'] == 'CANCELLED'


def test_context_isolated_per_robot_and_persisted_across_followup(agents):
    web, _, _, _, p, hub, calls, decisions = agents
    decisions.extend([{'action': 'final', 'reply': 'OPS-PRIVATE'}, {'action': 'final', 'reply': 'FILES-PRIVATE'}])
    reply = send(web, '@All 回答角色').json()
    ids = [r['id'] for r in reply['runs']]
    for id in ids: hub.advance(id)
    decisions.extend([{'action': 'final', 'reply': '后续答复'}, {'action': 'final', 'reply': '后续答复'}])
    second = send(web, '@All 继续', conversation_id=reply['conversation_id']).json()
    for run in second['runs']:
        hub.advance(run['id'])
        history = json.dumps(calls[-1][1:-2], ensure_ascii=False)
        old = next(p.store.get('agent_runs', id) for id in ids if p.store.get('agent_runs', id)['robot_id'] == run['robot_id'])
        assert old['reply'] in history
        assert ('OPS-PRIVATE' in history) != ('FILES-PRIVATE' in history)
    assert len(web.get('/api/conversations/' + reply['conversation_id']).json()['messages']) == 2


def test_offline_honest_old_robot_requires_upgrade_and_viewer_cannot_dispatch(agents):
    web, first, _, _, p, hub, _, _ = agents
    robot = p.store.get('robots', first['robot_id']); robot['last_seen'] = (utcnow() - timedelta(minutes=10)).isoformat(); p.store.put('robots', robot['id'], robot)
    reply = send(web, '@ops 检查').json(); id = reply['runs'][0]['id']; hub.advance(id)
    assert run_for(web, reply)['status'] == 'WAITING_DEVICE'
    robot['last_seen'] = stamp(); robot['capabilities'] = {}; p.store.put('robots', robot['id'], robot); hub.advance(id)
    assert '版本' in run_for(web, reply)['reply']
    assert web.post('/api/users', json={'username': 'read-only', 'password': 'viewer-test-password', 'role': 'viewer', 'groups': ['pilot']}).status_code == 200
    assert web.post('/api/logout', json={}).status_code == 200
    assert web.post('/api/login', json={'username': 'read-only', 'password': 'viewer-test-password'}).status_code == 200
    assert send(web, '@All 检查').status_code == 403
    assert web.get('/api/conversations/' + reply['conversation_id']).status_code == 404


def test_alias_uniqueness_and_all_does_not_include_revoked(agents):
    web, _, second, _, _, _, _, _ = agents
    assert web.put(f"/api/robots/{second['robot_id']}/profile", json={'alias': 'OPS'}).status_code == 409
    assert web.put(f"/api/robots/{second['robot_id']}/profile", json={'alias': 'All'}).status_code == 422
    assert web.post(f"/api/robots/{second['robot_id']}/revoke", json={}).status_code == 200
    assert len(send(web, '@All 检查').json()['runs']) == 1


def test_file_data_privacy_and_repeated_tool_finishes_from_existing_result(agents):
    web, first, _, headers, p, hub, calls, decisions = agents
    assert web.put(f"/api/robots/{first['robot_id']}/profile", json={'alias': 'ops', 'allowed_tools': ['log.tail'], 'allowed_paths': ['D:\\Logs'], 'max_steps': 1}).status_code == 200
    decisions.extend([{'action': 'tool', 'tool': 'log.tail', 'parameters': {'path': 'D:\\Logs\\app.log'}, 'reply': '读取日志'}, {'action': 'tool', 'tool': 'log.tail', 'parameters': {'path': 'D:\\Logs\\app.log'}, 'reply': '再次读取'}, {'action': 'final', 'reply': '已读取指定日志，详细内容保留在中台。'}])
    reply = send(web, '@ops 检查日志').json(); id = reply['runs'][0]['id']; hub.advance(id)
    command = p.store.get('agent_runs', id)['command_id']
    assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 200
    assert web.post(f'/agent/commands/{command}/result', headers=headers, json={'outcome': 'success', 'data': {'lines': ['PRIVATE-LOG-TEXT']}}).status_code == 200
    hub.advance(id)
    assert run_for(web, reply)['status'] == 'COMPLETED'
    assert '预算' not in run_for(web, reply)['reply']
    assert 'PRIVATE-LOG-TEXT' not in json.dumps(calls)
    assert len(p.store.all('agent_commands')) == 1


def test_profile_revision_change_blocks_pending_command(agents):
    web, first, _, headers, p, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'cpu.sample', 'parameters': {}, 'reply': '采样'})
    reply = send(web, '@ops 检查').json(); id = reply['runs'][0]['id']; hub.advance(id)
    command = p.store.get('agent_runs', id)['command_id']
    assert web.put(f"/api/robots/{first['robot_id']}/profile", json={'alias': 'ops', 'allowed_tools': []}).status_code == 200
    assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 409
    hub.advance(id)
    assert run_for(web, reply)['status'] == 'NEEDS_CENTRAL_ACTION'


def test_legacy_settings_client_preserves_global_instruction(agents):
    web, _, _, _, _, _, _, _ = agents
    assert web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'new-model'}).status_code == 200
    assert web.get('/api/settings').json()['central_instruction'] == '只按中台授权处理'
