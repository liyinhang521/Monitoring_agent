from platform_api.agent_protocol import agent_functions
from platform_api.models import path_allowed
from platform_api.agent_hub import AgentHub
from test_platform import env
import base64
import json

def test_linux_authorization_is_case_sensitive_and_bounded():
    assert path_allowed('/var/lib/robot/a.txt', ['/var/lib/robot'])
    assert not path_allowed('/var/lib/Robot/a.txt', ['/var/lib/robot'])
    assert not path_allowed('/var/lib/robot/../private/a.txt', ['/var/lib/robot'])
    assert not path_allowed('/var/lib/robot-other/a.txt', ['/var/lib/robot'])
    assert not path_allowed('/var/lib/robot/a.txt', ['C:\\Data'])

def test_linux_tool_descriptions_use_bash_and_systemd():
    functions = agent_functions({'allowed_tools': ['command.run', 'service.status', 'service.control']}, os_family='linux')
    descriptions = ' '.join(f['function']['description'] for f in functions)
    assert 'Bash' in descriptions and 'systemd' in descriptions
    assert 'PowerShell' not in descriptions and 'Windows' not in descriptions


def test_linux_chat_extracts_posix_scope_and_preserves_windows_behavior():
    assert AgentHub.task_paths('检查 "/srv/My Data" 下文件', {'capabilities': {'os_family': 'linux', 'agent_workspace': '/var/lib/robot/workspace'}}) == ['/srv/My Data', '/var/lib/robot/workspace']
    assert AgentHub.task_paths('检查 /srv/data', {'capabilities': {'os_family': 'linux'}}) == ['/srv/data']
    assert AgentHub.task_paths('检查 C:\\Data', {'capabilities': {'agent_workspace': 'C:\\Work'}}) == ['C:\\Data', 'C:\\Work']


def test_linux_task_creation_and_signed_dispatch_accept_posix_paths(env):
    web, robot, headers, app = env
    cap = {'os_family': 'linux', 'command_shell': 'bash', 'service_manager': 'systemd', 'agent_workspace': '/var/lib/robot/workspace'}
    body = {'title': 'Linux files', 'prompt': '检查 /srv/data', 'robot_ids': [robot['robot_id']], 'template': 'file', 'allowed_tools': ['file.inventory'], 'allowed_paths': ['/srv/data']}
    response = web.post('/api/tasks', json=body)
    assert response.status_code == 200, response.text
    snapshot = web.post('/agent/heartbeat', headers=headers, json={'boot_id': 'linux-boot', 'service_instance_id': 'systemd', 'capabilities': cap}).json()
    payload = json.loads(base64.b64decode(snapshot['payload']))
    assert payload['assignments'][0]['allowed_paths'] == ['/srv/data']
