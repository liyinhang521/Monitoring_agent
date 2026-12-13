"""Model function declarations for centrally authorized agent operations."""

READ_TOOLS = ('cpu.sample', 'process.list', 'service.status', 'file.inventory', 'log.tail')
AGENT_TOOLS = READ_TOOLS + ('file.read', 'file.write', 'command.run', 'service.control', 'desktop.launch')
FUNCTION_NAMES = {tool: tool.replace('.', '_') for tool in AGENT_TOOLS}
MANAGED_NAMES = {name: tool for tool, name in FUNCTION_NAMES.items()}


def agent_functions(profile, persistent=False, os_family='windows'):
    integer = lambda low, high: {'type': 'integer', 'minimum': low, 'maximum': high}
    text = {'type': 'string', 'maxLength': 512}
    definitions = {
        'cpu.sample': ('读取当前电脑 CPU 使用率。获得有效结果后直接回答；无需重复采样。', {'window_seconds': integer(1, 30)}, []),
        'process.list': ('查询本机运行进程。查询全部进程时省略 name；仅查询指定进程时填写完整进程名称。每条包含 session_id：0 表示服务会话，用户桌面看不到该程序的窗口。', {'limit': integer(1, 500), 'name': text}, []),
        'service.status': ('查询 Windows 服务状态。', {'service_name': text}, []),
        'file.inventory': ('读取用户明确指定目录内的文件列表。', {'path': text, 'limit': integer(1, 500), 'filter': text}, ['path']),
        'log.tail': ('读取用户明确指定的日志文件。', {'path': text, 'lines': integer(1, 500), 'max_bytes': integer(1, 65536)}, ['path']),
        'file.read': ('读取授权路径的 UTF-8 文本和 SHA256。修改已有文件前先读取。', {'path': text, 'max_bytes': integer(1, 65536)}, ['path']),
        'file.write': ('写入授权路径的 UTF-8 文本。替换已有文件必须提供刚读取的 SHA256；新建文件使用 new。', {'path': text, 'content': {'type': 'string', 'maxLength': 32768}, 'expected_sha256': text}, ['path', 'content', 'expected_sha256']),
        'command.run': ('按当前用户任务执行非交互 PowerShell，最多45秒。仅完成用户目标，不能自行扩大操作范围。结果包含退出码与真实输出。', {'script': {'type': 'string', 'maxLength': 32768}, 'working_directory': text, 'timeout_seconds': integer(1, 45)}, ['script', 'working_directory']),
        'service.control': ('按用户任务启停或重启明确指定的 Windows 服务。', {'service_name': text, 'action': {'type': 'string', 'enum': ['start', 'stop', 'restart']}}, ['service_name', 'action']),
        'desktop.launch': ('在用户当前登录的桌面会话中启动图形界面程序（如 UiPath Studio），窗口会真实显示在用户桌面。启动任何 GUI 程序必须使用它，不要用 command.run 启动。executable 为本机 .exe 绝对路径或已安装程序名。', {'executable': text, 'arguments': {'type': 'string', 'maxLength': 1024}, 'working_directory': text}, ['executable']),
    }
    if os_family == 'linux':
        for name in ('command.run', 'service.status', 'service.control'):
            description, properties, required = definitions[name]
            definitions[name] = (description.replace('PowerShell', 'Bash').replace('Windows 服务', 'systemd 服务'), properties, required)
    functions = []
    for tool in profile.get('allowed_tools', []):
        if tool not in definitions:
            continue
        description, properties, required = definitions[tool]
        functions.append({'type': 'function', 'function': {
            'name': FUNCTION_NAMES[tool], 'description': description,
            'parameters': {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False},
        }})
    if persistent:
        # Creating the explicitly requested continuous task is a central action;
        # local sampling belongs to the generated task after registration.
        functions = []
        functions.append({'type': 'function', 'function': {
            'name': 'create_persistent_task',
            'description': '仅在用户明确要求持续监控或定时执行时，为当前机器人创建持续任务。机器人会根据用户原始目标生成执行规则。',
            'parameters': {'type': 'object', 'properties': {
                'title': {'type': 'string', 'minLength': 1, 'maxLength': 160},
                'interval_seconds': integer(5, 86400),
            }, 'required': ['title', 'interval_seconds'], 'additionalProperties': False},
        }})
    return functions
