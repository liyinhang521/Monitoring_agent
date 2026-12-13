import base64
import json

import pytest
from pydantic import ValidationError
from platform_api.agent_hub import AgentHub
from platform_api.agent_protocol import agent_functions
from platform_api.models import Step
from test_platform import env
from test_agent_hub import agents, send


@pytest.mark.parametrize('name', ['', '   ', '\t\r\n'])
def test_all_processes_omits_empty_name_filter(name):
    step = Step(tool='process.list', parameters={'limit': 500, 'name': name})
    assert step.parameters == {'limit': 500}


def test_named_process_filter_is_preserved():
    assert Step(tool='process.list', parameters={'name': 'UiPath'}).parameters == {'name': 'UiPath'}


def test_execution_contract_has_bounded_content_and_valid_operations():
    Step(tool='file.write', parameters={'path': 'D:\\work\\x.txt', 'content': '', 'expected_sha256': 'new'})
    with pytest.raises(ValidationError):
        Step(tool='file.write', parameters={'path': 'D:\\work\\x.txt', 'content': 'x'})
    with pytest.raises(ValidationError):
        Step(tool='command.run', parameters={'script': 'x', 'working_directory': 'D:\\work', 'timeout_seconds': 46})
    with pytest.raises(ValidationError):
        Step(tool='service.control', parameters={'service_name': 'test', 'action': 'delete'})
    functions = agent_functions({'allowed_tools': ['file.read', 'file.write', 'command.run', 'service.control']})
    assert {f['function']['name'] for f in functions} == {'file_read', 'file_write', 'command_run', 'service_control'}


def test_explicit_paths_and_default_workspace_need_no_profile_form():
    row = {'capabilities': {'agent_workspace': 'C:\\ProgramData\\Robot\\workspace'}}
    paths = AgentHub.task_paths('修改 "D:\\work area\\file.txt" 并查看 D:\\logs，返回结果', row)
    assert 'D:\\work area\\file.txt' in paths
    assert 'D:\\logs' in paths
    assert row['capabilities']['agent_workspace'] in paths
    assert 'C:\\' not in paths


def test_desktop_launch_requires_executable_and_bounded_arguments():
    Step(tool='desktop.launch', parameters={'executable': 'C:\\Program Files\\UiPath\\Studio\\UiPath.Studio.exe', 'arguments': '--new'})
    with pytest.raises(ValidationError):
        Step(tool='desktop.launch', parameters={'executable': '   '})
    with pytest.raises(ValidationError):
        Step(tool='desktop.launch', parameters={'executable': 'C:\\app.exe', 'script': 'Start-Process app'})
    with pytest.raises(ValidationError):
        Step(tool='desktop.launch', parameters={'executable': 'C:\\app.exe', 'arguments': 'a' * 1025})
    functions = agent_functions({'allowed_tools': ['desktop.launch']})
    assert [f['function']['name'] for f in functions] == ['desktop_launch']
    assert functions[0]['function']['parameters']['required'] == ['executable']


def test_desktop_launch_is_available_to_windows_agents_only_by_capability():
    from platform_api.agent_protocol import AGENT_TOOLS, FUNCTION_NAMES, MANAGED_NAMES
    assert 'desktop.launch' in AGENT_TOOLS
    assert MANAGED_NAMES[FUNCTION_NAMES['desktop.launch']] == 'desktop.launch'
    assert agent_functions({'allowed_tools': ['command.run']})[0]['function']['name'] == 'command_run'


def test_viewing_or_stopping_continuous_tasks_does_not_create_new_tasks():
    assert not AgentHub.persistent_requested('查看持续任务列表')
    assert not AgentHub.persistent_requested('停止持续 CPU 监控任务')
    assert AgentHub.persistent_requested('创建持续任务，每5秒监控 CPU')


def test_heartbeat_delivers_only_fields_the_robot_contract_accepts(agents):
    web, robot, _, headers, platform, hub, _, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {'limit': 20}})
    reply = send(web, '@test 你本机运行了什么程序').json()
    hub.advance(reply['runs'][0]['id'])
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={
        'boot_id': 'boot', 'service_instance_id': 'service',
        'capabilities': {'agent_loop_supported': True, 'tools': ['process.list']},
    })
    assert heartbeat.status_code == 200
    payload = json.loads(base64.b64decode(heartbeat.json()['payload']))
    commands = payload['agent_commands']
    assert len(commands) == 1
    # 机器人按严格未知成员拒绝解析，多一个内部字段就会让整包快照校验失败。
    assert set(commands[0]) == {
        'id', 'run_id', 'robot_id', 'step', 'allowed_tools', 'allowed_paths', 'authorization_ref', 'expires_at',
    }


def test_server_claim_rechecks_signed_execution_scope(agents):
    web, robot, _, headers, platform, hub, _, decisions = agents
    row = platform.store.get('robots', robot['robot_id'])
    row['capabilities']['tools'] += ['file.write', 'command.run']
    row['capabilities']['agent_workspace'] = 'D:\\robot-workspace'
    platform.store.put('robots', row['id'], row)
    with platform.store.tx() as c:
        platform.store.delete('robot_profiles', row['id'], c)
    decisions.append({'action': 'tool', 'tool': 'file.write', 'parameters': {'path': 'D:\\robot-workspace\\test.txt', 'content': 'x', 'expected_sha256': 'new'}})
    response = send(web, '@test 创建文本文件').json()
    run_id = response['runs'][0]['id']; hub.advance(run_id)
    run = platform.store.get('agent_runs', run_id)
    assert run['status'] == 'WAITING_TOOL'
    command = platform.store.get('agent_commands', run['command_id'])
    assert command['allowed_paths'] == ['D:\\robot-workspace']
    platform.store.put('users', run['user_id'], platform.store.get('users', run['user_id']) | {'disabled': True})
    assert web.post(f"/agent/commands/{command['id']}/claim", headers=headers, json={}).status_code == 403
