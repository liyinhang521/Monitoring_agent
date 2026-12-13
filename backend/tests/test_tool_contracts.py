"""工具契约一致性守护。

同一份工具清单分散在：中台声明(models.TOOLS)、模型函数(agent_protocol)、
机器人能力(Authorization.Tools)、修复观察写操作表(operations)、前端文案。
历史上新增/删除工具或下发字段时曾出现两侧漂移，导致“工具下发成功但用户看不到效果”。
这里用测试把跨层一致性钉住，任何一侧漏改都会立即失败。
"""
import base64
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from platform_api.agent_protocol import AGENT_TOOLS, FUNCTION_NAMES, MANAGED_NAMES, agent_functions
from platform_api.models import TOOLS, Step
from test_agent_hub import agents, send  # noqa: F401  夹具复用
from test_platform import env  # noqa: F401  agents 夹具依赖 env

ROOT = Path(__file__).resolve().parents[2]
# 只能由中台独立重启指令下发，不进入对话工具函数。
DEVICE_ONLY_TOOLS = {'computer.reboot'}
CONSOLE_SOURCES = ('frontend/src/Workspace.tsx', 'frontend/src/Operations.tsx')
# 机器人严格反序列化器只接受这些顶层字段；多一个整包心跳都会被拒。
SNAPSHOT_FIELDS = {'robot_id', 'issued_at', 'expires_at', 'assignments', 'triggers', 'commands', 'agent_commands'}


def test_every_declared_tool_is_offered_to_the_model_or_explicitly_device_only():
    assert set(AGENT_TOOLS) <= TOOLS
    assert TOOLS - set(AGENT_TOOLS) == DEVICE_ONLY_TOOLS


def test_every_declared_tool_has_a_bounded_parameter_contract():
    with pytest.raises(ValidationError):
        Step(tool='unknown.tool', parameters={})
    for tool in TOOLS:
        try:
            Step(tool=tool, parameters={})
        except ValidationError as invalid:
            assert '工具或参数不在受管范围' not in str(invalid), tool


def test_every_agent_tool_has_a_unique_model_function_and_reverse_mapping():
    functions = agent_functions({'allowed_tools': sorted(AGENT_TOOLS)})
    assert {item['function']['name'] for item in functions} == {FUNCTION_NAMES[tool] for tool in AGENT_TOOLS}
    assert len(set(FUNCTION_NAMES.values())) == len(FUNCTION_NAMES)
    for name, tool in MANAGED_NAMES.items():
        assert FUNCTION_NAMES[tool] == name
    for item in functions:
        schema = item['function']['parameters']
        assert item['function']['description'].strip(), item['function']['name']
        assert schema['type'] == 'object' and schema['additionalProperties'] is False


def test_gui_capability_is_presented_as_a_desktop_session_tool():
    functions = agent_functions({'allowed_tools': ['desktop.launch']})
    description = functions[0]['function']['description']
    assert '桌面' in description and 'command.run' in description


def test_console_labels_cover_every_declared_tool():
    for relative in CONSOLE_SOURCES:
        text = (ROOT / relative).read_text(encoding='utf-8')
        missing = [tool for tool in sorted(TOOLS) if f"'{tool}':" not in text]
        assert not missing, f'{relative} 缺少工具中文文案：{missing}'


def test_desktop_launch_visibility_evidence_is_never_withheld():
    from platform_api.agent_hub import AgentHub
    data = {'process_id': 9, 'session_id': 1, 'visible': True, 'executable': 'C:\\App\\x.exe',
            'working_directory': 'C:\\App', 'collected_at': '2026-12-13T00:00:00Z'}
    hidden = AgentHub.tool_feedback('desktop.launch', data, False)
    assert hidden['visible'] is True and hidden['session_id'] == 1
    assert 'executable' not in hidden and 'working_directory' not in hidden
    assert AgentHub.tool_feedback('log.tail', {'lines': ['secret']}, False)['detail_withheld'] is True
    assert AgentHub.tool_feedback('cpu.sample', {'value': 5.0, 'unit': '%'}, False) == {'value': 5.0, 'unit': '%'}


def test_heartbeat_snapshot_keeps_only_fields_the_robot_contract_accepts(agents):  # noqa: F811
    web, robot, _, headers, platform, hub, calls, decisions = agents
    decisions.append({'action': 'tool', 'tool': 'process.list', 'parameters': {'limit': 5}})
    reply = send(web, '@ops 你本机有哪些进程').json()
    hub.advance(reply['runs'][0]['id'])
    heartbeat = web.post('/agent/heartbeat', headers=headers, json={
        'boot_id': 'boot', 'service_instance_id': 'service',
        'capabilities': {'agent_loop_supported': True, 'tools': ['process.list']},
    })
    assert heartbeat.status_code == 200
    payload = json.loads(base64.b64decode(heartbeat.json()['payload']))
    assert set(payload) == SNAPSHOT_FIELDS
    for command in payload['agent_commands']:
        assert set(command) == {'id', 'run_id', 'robot_id', 'step', 'allowed_tools', 'allowed_paths', 'authorization_ref', 'expires_at'}
