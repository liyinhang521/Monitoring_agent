import httpx

from platform_api.planner import Planner
from test_platform import env


def test_reasoning_model_switches_to_responses_and_keeps_native_tool_feedback(env, monkeypatch):
    import json
    from platform_api.agent_protocol import agent_functions
    web, _, _, app = env
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'reasoning-tools'})
    original_client = httpx.Client
    requests = []
    def provider(request):
        body = json.loads(request.content); requests.append((request.url.path, body))
        if request.url.path.endswith('/chat/completions'):
            return httpx.Response(500, json='Function tools with reasoning_effort are not supported for model in /v1/chat/completions. Use /v1/responses.')
        assert body['store'] is False
        if any(m.get('type') == 'function_call_output' for m in body['input']):
            output = [m for m in body['input'] if m.get('type') == 'function_call_output'][0]
            assert output['call_id'] == 'cpu1'; assert '25' in output['output']
            return httpx.Response(200, json={'status': 'completed', 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'CPU 25%'}]}]})
        assert body['tools'][0]['name'] == 'cpu_sample'
        return httpx.Response(200, json={'status': 'completed', 'output': [{'type': 'function_call', 'call_id': 'cpu1', 'name': 'cpu_sample', 'arguments': '{"window_seconds":1}'}]})
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original_client(transport=httpx.MockTransport(provider), **kwargs))
    planner = Planner(app.state.platform)
    try:
        tools = agent_functions({'allowed_tools': ['cpu.sample']})
        messages = [{'role': 'user', 'content': 'CPU?'}]
        decision = planner.agent_gateway(messages, tools)
        assert decision['tool'] == 'cpu.sample'
        result = planner.agent_gateway(messages + [decision['_assistant'], {'role': 'tool', 'tool_call_id': 'cpu1', 'content': '{"value":25}'}], tools)
        assert result == {'action': 'final', 'reply': 'CPU 25%'}
        assert [path for path, _ in requests] == ['/v1/chat/completions', '/v1/responses', '/v1/responses']
    finally:
        planner.checkpoint_connection.close()


def test_explicit_continuous_task_requires_authorized_central_function(env, monkeypatch):
    import json
    from platform_api.agent_protocol import agent_functions
    web, _, _, app = env
    web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'reasoning-tools'})
    original_client = httpx.Client
    def provider(request):
        body = json.loads(request.content)
        assert body['tool_choice'] == 'required'
        if request.url.path.endswith('/chat/completions'):
            assert [t['function']['name'] for t in body['tools']] == ['create_persistent_task']
            return httpx.Response(500, json='Function tools with reasoning_effort are not supported')
        assert [t['name'] for t in body['tools']] == ['create_persistent_task']
        return httpx.Response(200, json={'output': [{'type': 'function_call', 'call_id': 'schedule1', 'name': 'create_persistent_task', 'arguments': '{"title":"CPU monitoring","interval_seconds":5}'}]})
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original_client(transport=httpx.MockTransport(provider), **kwargs))
    planner = Planner(app.state.platform)
    try:
        tools = agent_functions({'allowed_tools': ['cpu.sample']}, persistent=True)
        decision = planner.agent_gateway([{'role': 'user', 'content': 'Create a continuous task'}], tools)
        assert decision['action'] == 'schedule' and decision['interval_seconds'] == 5
    finally:
        planner.checkpoint_connection.close()


def test_default_temperature_model_can_use_chat_and_structured_gateway(env, monkeypatch):
    web, _, _, app = env
    assert web.put('/api/settings', json={'model_base_url': 'http://localhost:9999/v1', 'model_name': 'default-temperature-only'}).status_code == 200
    original_client = httpx.Client
    def provider(request):
        import json
        body = json.loads(request.content)
        if 'temperature' in body:
            return httpx.Response(400, json={'error': {'code': 'unsupported_value', 'param': 'temperature'}})
        content = '{"ok":true}' if body.get('response_format') == {'type': 'json_object'} else 'OK'
        return httpx.Response(200, json={'choices': [{'message': {'content': content}}]})
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: original_client(transport=httpx.MockTransport(provider), **kwargs))
    planner = Planner(app.state.platform)
    try:
        assert planner.gateway([{'role': 'user', 'content': 'Reply with OK.'}], structured=False) == 'OK'
        assert planner.gateway([{'role': 'user', 'content': 'Return JSON.'}], structured=True) == '{"ok":true}'
    finally:
        planner.checkpoint_connection.close()
