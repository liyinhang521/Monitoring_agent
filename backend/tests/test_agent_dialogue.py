import json

import httpx

from platform_api.planner import Planner
from platform_api.store import stamp
from test_agent_hub import agents, send, run_for
from test_platform import env


def test_connected_robot_uses_machine_alias_and_available_capabilities(env):
    _, robot, _, app = env
    hub = app.state.platform.agent_hub
    row = app.state.platform.store.get('robots', robot['robot_id'])
    row['capabilities'] = {'tools': ['cpu.sample', 'process.list', 'file.inventory']}
    profile = hub.profile(row)
    assert profile['alias'] == 'test'
    assert set(profile['allowed_tools']) == set(row['capabilities']['tools'])


def test_native_tool_messages_complete_multiple_actions_without_profile_step_limit(agents, monkeypatch):
    web, robot, _, headers, platform, hub, _, _ = agents
    assert callable(getattr(Planner, 'agent_gateway', None)), 'Agent dialogue must use native function calling.'
    profile = platform.store.get('robot_profiles', robot['robot_id'])
    profile['max_steps'] = 1
    platform.store.put('robot_profiles', robot['robot_id'], profile)
    planner = Planner(platform)
    monkeypatch.setattr(hub, 'planner', lambda: planner)
    original_client = httpx.Client
    requests = []

    def provider(request):
        body = json.loads(request.content)
        requests.append(body)
        feedback = [m for m in body['messages'] if m['role'] == 'tool']
        if not feedback:
            message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'cpu-call', 'type': 'function', 'function': {'name': 'cpu_sample', 'arguments': '{"window_seconds":1}'}}]}
        elif len(feedback) == 1:
            assert json.loads(feedback[0]['content'])['data']['value'] == 28
            assert feedback[0]['tool_call_id'] == 'cpu-call'
            message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'process-call', 'type': 'function', 'function': {'name': 'process_list', 'arguments': '{"limit":10}'}}]}
        else:
            message = {'role': 'assistant', 'content': 'CPU 使用率为 28%，已检查当前进程。'}
        return httpx.Response(200, json={'choices': [{'message': message}]})

    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original_client(transport=httpx.MockTransport(provider), **kwargs))
    try:
        reply = send(web, '@ops 检查 CPU 和进程').json()
        run_id = reply['runs'][0]['id']
        hub.advance(run_id)
        for data in ({'value': 28, 'unit': '%', 'collected_at': stamp()}, {'processes': [], 'collected_at': stamp()}):
            run = platform.store.get('agent_runs', run_id)
            command = run['command_id']
            assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 200
            assert web.post(f'/agent/commands/{command}/result', headers=headers, json={'outcome': 'success', 'data': data}).status_code == 200
            hub.advance(run_id)
        run = run_for(web, reply)
        assert run['status'] == 'COMPLETED'
        assert len(run['steps']) == 2
        assert '28%' in run['reply']
        assert requests[0]['tools']
        assert 'response_format' not in requests[0]
    finally:
        planner.checkpoint_connection.close()


def test_repeated_successful_tool_request_summarizes_evidence_instead_of_sampling_again(agents):
    web, _, _, headers, platform, hub, _, decisions = agents
    decisions += [
        {'action': 'tool', 'tool': 'cpu.sample', 'parameters': {}, 'reply': '检查 CPU'},
        {'action': 'tool', 'tool': 'cpu.sample', 'parameters': {}, 'reply': '再次检查 CPU'},
        {'action': 'final', 'reply': '当前 CPU 使用率为 35%。'},
    ]
    reply = send(web, '@ops 当前 CPU 使用情况怎么样').json()
    run_id = reply['runs'][0]['id']
    hub.advance(run_id)
    command = platform.store.get('agent_runs', run_id)['command_id']
    assert web.post(f'/agent/commands/{command}/claim', headers=headers, json={}).status_code == 200
    assert web.post(f'/agent/commands/{command}/result', headers=headers, json={'outcome': 'success', 'data': {'value': 35, 'unit': '%'}}).status_code == 200
    hub.advance(run_id)
    run = run_for(web, reply)
    assert run['status'] == 'COMPLETED'
    assert len(run['steps']) == 1
    assert '35%' in run['reply']


def test_agent_creates_persistent_task_from_explicit_user_request(agents):
    web, robot, _, _, platform, hub, _, decisions = agents
    decisions.append({'action': 'schedule', 'title': 'CPU 持续监控', 'interval_seconds': 60, 'reply': '已开始每分钟监控 CPU。'})
    reply = send(web, '@ops 每分钟监控 CPU，创建持续任务').json()
    hub.advance(reply['runs'][0]['id'])
    run = run_for(web, reply)
    assert run['status'] == 'COMPLETED'
    task = platform.store.get('tasks', run['task_id'])
    assert task['robot_ids'] == [robot['robot_id']]
    assert task['plan_mode'] == 'model'
    assert task['interval_seconds'] == 60
    assert task['prompt'] == '每分钟监控 CPU，创建持续任务'
    assert platform.store.find('assignments', 'task_id', task['id'])
    hub.advance(run['id'])
    assert len([t for t in platform.store.all('tasks') if t.get('origin_run_id') == run['id']]) == 1


def test_ordinary_question_cannot_create_persistent_task(agents):
    web, _, _, _, platform, hub, _, decisions = agents
    decisions.append({'action': 'schedule', 'title': 'CPU 监控', 'interval_seconds': 60, 'reply': '开始监控'})
    reply = send(web, '@ops 当前 CPU 多少').json()
    hub.advance(reply['runs'][0]['id'])
    assert run_for(web, reply)['status'] != 'COMPLETED'
    assert platform.store.all('tasks') == []
