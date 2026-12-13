"""Explicit one-shot device commands, card projection and bounded chat parsing."""
import re

from fastapi import HTTPException

from .store import stamp, uid


def parse_reboot_message(message):
    message = redact_chat_credentials(message)
    message = re.sub(r'[^，,。;；\n]*\[登录凭据已隐藏[^\]]*\][，,。;；\n]*', '', message)
    if re.search(r'不要|别|不能|禁止|不允许|暂不|无需|如果|假如|是否|能否|能不能|为什么|如何|怎么|吗|[?？`“”「」"\']', message):
        return None
    # Only complete, known reboot commands count as explicit authorization.
    shell = re.fullmatch(r'(?:执行\s*PowerShell\s*(?:指令|命令)\s*[:：]?\s*)?Restart-Computer(?:\s+(-Force))?\s*[。！!]?', message.strip(), re.I)
    if shell:
        return {'force_apps_closed': bool(shell.group(1)), 'auto_login_once': False}
    message = re.sub(r'^(?:请\s*)?使用\s*computer\.reboot\s*工具\s*', '', message, flags=re.I)
    text = re.sub(r'[\s，,。！!]+', '', message).lower()
    if re.fullmatch(r'(?:请|麻烦|帮我|帮忙|你|现在|立即|马上|执行|进行|要求|我需要)*(强制)?重启(?:(?:这台|你的|你自己的|当前)?(?:电脑|计算机|机器|设备)|本机|机器人)?(?:一次|一下)?(?:(?:并|然后|后|之后)(?:自动登录)?(?:进入桌面|自动登录|登录进入桌面))?(?:吧)?', text):
        return {'force_apps_closed': '强制' in text, 'auto_login_once': '桌面' in text or '登录' in text}
    if re.fullmatch(r'(?:please\s+)?(?:force\s+)?(?:reboot|restart)(?:\s+(?:this\s+|the\s+)?(?:computer|pc|device))?(?:\s+now)?(?:\s+and\s+(?:log\s+in|enter\s+the\s+desktop))?[.!]?', message.strip().lower()):
        return {'force_apps_closed': bool(re.search(r'\bforce\b', message, re.I)), 'auto_login_once': bool(re.search(r'log\s+in|desktop', message, re.I))}
    return None


def redact_chat_credentials(message):
    # Never extract credentials from chat for use by the operating system.
    return re.sub(r'(?:(?:windows|电脑|本机)[的\s]*)?(?:(?:登录|开机|账户|账号)[的\s]*)?(?:密码|password)\s*(?:是|为|[:：=])\s*[^，,。;；\r\n]+', '[登录凭据已隐藏，请使用专用配置窗口]', message, flags=re.I)


def command_summary(operation):
    return {'type': 'computer.reboot', **{k: operation.get(k) for k in ('task_id', 'operation_id', 'status', 'force_apps_closed', 'auto_login_once', 'login_cleanup', 'desktop_verified', 'auto_login_reason')}}


def create_reboot_card(platform, user, robot_ids, reason, force_apps_closed=False, request_id=None, title='重启电脑', *, auto_login_once=False):
    if user['role'] not in ('admin', 'approver'):
        raise HTTPException(403, '重启电脑需要管理员或审批角色的明确授权')
    reason = redact_chat_credentials(reason).strip()
    if not reason or len(reason) > 1000:
        raise HTTPException(400, '重启原因需为 1 到 1000 个字符')
    store = platform.store
    with store.tx() as c:
        if request_id:
            previous = next((t for t in store.all('tasks', c) if t.get('command_request_id') == request_id and t.get('created_by') == user['id']), None)
            if previous:
                if set(previous['robot_ids']) != set(robot_ids) or previous['prompt'] != reason or previous.get('force_apps_closed', False) != force_apps_closed or previous.get('auto_login_once', False) != auto_login_once:
                    raise HTTPException(409, '同一指令标识不能对应不同的重启请求')
                return previous | {'assignments': [a for a in store.all('assignments', c) if a['task_id'] == previous['id']], 'operations': [o for o in store.all('reboots', c) if o.get('task_id') == previous['id']]}
        for robot_id in robot_ids:
            robot = platform.robot_for_actor(user, robot_id, c)
            if robot['revoked']:
                raise HTTPException(409, '已撤销员工不能重启')
            platform.require_assignment_slot(robot, c)
            caps = robot.get('capabilities', {})
            if caps.get('reboot_available') is False:
                raise HTTPException(409, f"{robot['name']} 当前不能重启：{caps.get('reboot_capability_reason') or '设备未具备重启权限'}")
            if auto_login_once and caps.get('os_family') == 'linux':
                raise HTTPException(409, f"{robot['name']} 是 Linux 机器人，不支持重启后自动登录桌面；未下发指令")
            if force_apps_closed and not robot.get('capabilities', {}).get('reboot_force_supported', False):
                raise HTTPException(409, '此员工尚未上报强制重启能力，请先更新后台机器人并等待心跳')
            if any(o['robot_id'] == robot_id and o['status'] in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING', 'SUBMITTED', 'VERIFYING_LOGIN', 'OUTCOME_UNKNOWN') for o in store.all('reboots', c)):
                raise HTTPException(409, '该电脑已有未结束的重启指令，请先查看原卡片的执行状态')
        task_id = uid()
        task = {'id': task_id, 'title': title, 'prompt': reason, 'plan_mode': 'command', 'template': 'reboot', 'robot_ids': robot_ids, 'allowed_tools': ['computer.reboot'], 'allowed_paths': [], 'interval_seconds': 0, 'valid_until': None, 'depends_on_task_id': None, 'status': 'RUNNING', 'created_at': stamp(), 'created_by': user['id'], 'task_revision': 1, 'force_apps_closed': force_apps_closed, 'command_request_id': request_id}
        task['auto_login_once'] = auto_login_once
        store.put('tasks', task_id, task, c)
        assignments, operations = [], []
        for robot_id in robot_ids:
            assignment = {k: task[k] for k in ('prompt', 'plan_mode', 'template', 'allowed_tools', 'allowed_paths', 'interval_seconds', 'valid_until', 'depends_on_task_id', 'task_revision')}
            assignment.update(id=uid(), task_id=task_id, robot_id=robot_id, desired_state='RUNNING', status='DISPATCHED', control_seq=1, planning_attempts=0, repair_count=0, created_at=stamp())
            store.put('assignments', assignment['id'], assignment, c)
            operation = platform.create_reboot(robot_id, reason, 'human:' + user['id'], conn=c, force_apps_closed=force_apps_closed, task_id=task_id, assignment_id=assignment['id'], auto_login_once=auto_login_once)
            assignments.append(assignment)
            operations.append(operation)
            sync_reboot_card(platform, operation, c)
        store.audit('task_created', {'title': title, 'allowed_tools': ['computer.reboot'], 'execution': 'once', 'force_apps_closed': force_apps_closed}, user['id'], c, task_id=task_id)
        return task | {'assignments': assignments, 'operations': operations}


def sync_reboot_card(platform, operation, conn):
    store = platform.store
    task = store.get('tasks', operation.get('task_id', ''), conn)
    if not task or task.get('plan_mode') != 'command':
        return
    state = operation['status']
    terminal = state in ('VERIFIED', 'FAILED', 'CANCELLED', 'EXPIRED')
    outcome = 'success' if state == 'VERIFIED' else 'error' if state in ('FAILED', 'EXPIRED') else 'cancelled' if state == 'CANCELLED' else 'pending' if state in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING', 'SUBMITTED', 'VERIFYING_LOGIN') else 'outcome_unknown'
    result_id = 'reboot:' + operation['operation_id']
    data = {'operation_id': operation['operation_id'], 'status': state, 'force_apps_closed': operation.get('force_apps_closed', False), 'original_boot_id': operation.get('original_boot_id'), 'new_boot_id': operation.get('new_boot_id'), 'error': operation.get('error')}
    data.update({k: operation.get(k) for k in ('auto_login_once', 'desktop_verified', 'login_cleanup', 'auto_login_reason')})
    store.put('results', result_id, {'id': result_id, 'robot_id': operation['robot_id'], 'task_id': task['id'], 'assignment_id': operation.get('assignment_id'), 'type': 'execution_result', 'created_at': operation['created_at'], 'received_at': stamp(), 'data': {'outcome': outcome, 'execution_phase': 'normal', 'started_at': operation['created_at'], 'finished_at': stamp() if terminal else None, 'error': operation.get('error'), 'tool_results': [{'tool': 'computer.reboot', 'data': data}]}}, conn)
    assignment = store.get('assignments', operation.get('assignment_id', ''), conn)
    if assignment:
        assignment['status'] = 'COMPLETED' if state == 'VERIFIED' else 'FAILED' if state == 'FAILED' else 'EXPIRED' if state == 'EXPIRED' else 'STOPPED' if state == 'CANCELLED' else 'RUNNING' if state in ('SUBMITTED', 'OUTCOME_UNKNOWN', 'VERIFYING_LOGIN') else 'DISPATCHED'
        if terminal and assignment['desired_state'] != 'STOPPED':
            assignment.update(desired_state='STOPPED', control_seq=assignment['control_seq'] + 1)
        store.put('assignments', assignment['id'], assignment, conn)
    operations = [o for o in store.all('reboots', conn) if o.get('task_id') == task['id']]
    states = {o['status'] for o in operations}
    if states and states <= {'VERIFIED'}:
        task['status'] = 'COMPLETED'
    elif states and states <= {'VERIFIED', 'FAILED', 'CANCELLED', 'EXPIRED'}:
        task['status'] = 'ERROR' if states & {'FAILED', 'EXPIRED'} else 'STOPPED'
    else:
        task['status'] = 'RUNNING'
    store.put('tasks', task['id'], task, conn)
