from datetime import datetime, timedelta, timezone
import json
import math
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException

from .config import Settings
from .models import Register, TriggerDefinition, path_allowed
from .security import Secrets, canonical, digest
from .store import Store, stamp, uid, utcnow
from .reboot_commands import sync_reboot_card


def error(status, detail):
    raise HTTPException(status, detail)


def dt(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


class Platform:
    def __init__(self, config: Settings):
        self.config = config
        self.store = Store(config.data_dir / 'platform.db')
        self.secrets = Secrets(config.data_dir / 'secrets')
        self.planner = None
        self.agent_hub = None
        from .operations import Operations
        self.operations = Operations(self)

    def settings(self, conn=None):
        return self.store.get('settings', 'main', conn) or {'id': 'main', 'model_base_url': '', 'model_name': '', 'model_key_encrypted': '', 'data_retention_days': 30, 'lease_seconds': self.config.lease_seconds}

    def public_settings(self):
        s = self.settings()
        from .operations import MAIL_DEFAULTS
        return {k: s[k] for k in ('model_base_url', 'model_name', 'data_retention_days', 'lease_seconds')} | {k: s.get(k, v) for k, v in MAIL_DEFAULTS.items()} | {'smtp_password_configured': bool(s.get('smtp_password_encrypted')), 'model_configured': bool(s['model_base_url'] and s['model_name']), 'central_instruction': s.get('central_instruction', '遵循中台目标和授权范围。使用真实工具结果完成任务；缺少权限或条件时向中台报告，不得自行扩权。')}

    def validate_model_url(self, value):
        if not value:
            return
        u = urlsplit(value)
        loopback = u.hostname in ('localhost', '127.0.0.1', '::1')
        if u.username or u.password or u.query or u.fragment or not u.hostname or (u.scheme != 'https' and not (loopback and self.config.allow_loopback_http and u.scheme == 'http')):
            error(400, '模型地址需 HTTPS；仅开发环境允许本机 HTTP，不允许内嵌凭证或重定向参数')
        if not loopback and u.hostname not in self.config.model_allowed_hosts:
            error(400, '该模型主机不在部署批准清单中，请由运维配置 config/model-allowed-hosts.txt 或 PLATFORM_MODEL_ALLOWED_HOSTS')

    def actor_can_robot(self, actor, robot):
        return actor['role'] == 'admin' or robot['group_name'] in actor.get('groups', [])

    def visible_robots(self, actor, conn=None):
        return [r for r in self.store.all('robots', conn) if self.actor_can_robot(actor, r)]

    def public_robot(self, row):
        safe = {k: v for k, v in row.items() if k not in ('token_hash',)}
        safe['status'] = 'REVOKED' if row['revoked'] else ('ONLINE' if utcnow() - dt(row['last_seen']) < timedelta(seconds=self.settings().get('heartbeat_timeout_seconds', 90)) else 'OFFLINE')
        return safe

    def robot_for_actor(self, actor, id, conn=None):
        row = self.store.get('robots', id, conn)
        if not row or not self.actor_can_robot(actor, row):
            error(404, '未找到可访问的员工')
        return row

    def task_for_actor(self, actor, id, conn=None):
        row = self.store.get('tasks', id, conn)
        visible = {r['id'] for r in self.visible_robots(actor, conn)}
        if not row or not set(row['robot_ids']) <= visible:
            error(404, '未找到可访问的任务')
        return row

    def require_write(self, actor, task=None):
        if actor['role'] not in ('admin', 'owner', 'approver'):
            error(403, '当前角色无操作权限')
        if task and actor['role'] != 'admin' and task['created_by'] != actor['id']:
            error(403, '仅任务负责人或管理员可修改任务')

    def require_assignment_slot(self, robot, conn):
        count, = conn.execute("""SELECT COUNT(*) FROM records WHERE kind='assignments'
            AND json_extract(body,'$.robot_id')=? AND body->>'desired_state'!='STOPPED'""", (robot['id'],)).fetchone()
        if count >= 200:
            error(409, f"{robot['name']} 已有 200 个未停止的任务分配，请先停止不再需要的任务")

    def create_task(self, actor, body, origin_run_id=None):
        self.require_write(actor)
        if body.force_apps_closed:
            error(400, '强制重启需要独立的单次重启指令')
        if 'computer.reboot' in body.allowed_tools:
            error(400, '重启必须使用独立的单次指令')
        if body.valid_until and body.valid_until <= utcnow():
            error(400, '任务有效期已到期')
        with self.store.tx() as c:
            if origin_run_id:
                previous = next((t for t in self.store.all('tasks', c) if t.get('origin_run_id') == origin_run_id), None)
                if previous:
                    return previous | {'assignments': self.store.find('assignments', 'task_id', previous['id'], c)}
            if body.depends_on_task_id:
                source = self.task_for_actor(actor, body.depends_on_task_id, c)
                if source['status'] == 'STOPPED':
                    error(409, '前置任务已经停止')
            for robot_id in body.robot_ids:
                robot = self.robot_for_actor(actor, robot_id, c)
                if robot['revoked']:
                    error(409, '不能给已撤销机器人下发任务')
                self.require_assignment_slot(robot, c)
            task_id = uid()
            row = body.model_dump(mode='json') | {'id': task_id, 'status': 'RUNNING', 'created_at': stamp(), 'created_by': actor['id'], 'task_revision': 1}
            if origin_run_id:
                row['origin_run_id'] = origin_run_id
            self.store.put('tasks', task_id, row, c)
            assignments = []
            for robot_id in body.robot_ids:
                assignment_id = uid()
                assignment = {k: row[k] for k in ('prompt', 'plan_mode', 'template', 'allowed_tools', 'allowed_paths', 'interval_seconds', 'valid_until', 'task_revision', 'depends_on_task_id')}
                assignment.update(id=assignment_id, task_id=task_id, robot_id=robot_id, desired_state='RUNNING', status='DISPATCHED', control_seq=1, planning_attempts=0, repair_count=0, created_at=stamp())
                self.store.put('assignments', assignment_id, assignment, c)
                assignments.append(assignment)
            self.store.audit('task_created', {'title': body.title, 'allowed_tools': body.allowed_tools}, actor['id'], c, task_id=task_id)
        return row | {'assignments': assignments}

    def assignment(self, robot_id, id, conn=None, active=False):
        a = self.store.get('assignments', id, conn)
        if not a or a['robot_id'] != robot_id:
            error(404, '未找到所属任务分配')
        if active:
            device = self.store.get('robots', robot_id, conn)
            if not device or device['revoked']:
                error(403, '员工身份已撤销')
        if active and (a['desired_state'] != 'RUNNING' or (a.get('valid_until') and dt(a['valid_until']) <= utcnow())):
            error(409, '父任务已暂停、停止或到期')
        return a

    def authorize_definition(self, robot_id, assignment, definition: TriggerDefinition, conn=None):
        a = self.assignment(robot_id, assignment, conn, active=True)
        d = definition.model_dump(exclude_none=True)
        if not {s.tool for s in definition.script.steps} <= set(a['allowed_tools']):
            error(403, 'Trigger 动作超出父任务授权')
        if definition.type == 'condition' and 'cpu.sample' not in a['allowed_tools']:
            error(403, '条件指标未获父任务授权')
        if definition.type == 'service_state' and 'service.status' not in a['allowed_tools']:
            error(403, '服务事件源未获授权')
        if definition.type == 'file_change' and ('file.inventory' not in a['allowed_tools'] or not path_allowed(definition.path, a['allowed_paths'])):
            error(403, '文件事件源未获授权')
        for step in definition.script.steps:
            if step.tool in ('file.inventory', 'log.tail', 'file.read', 'file.write') and not path_allowed(step.parameters['path'], a['allowed_paths']):
                error(403, '脚本路径超出父任务授权')
            if step.tool == 'command.run' and not path_allowed(step.parameters['working_directory'], a['allowed_paths']):
                error(403, '命令工作目录超出父任务授权')
        if definition.type == 'task_result':
            self.assignment(robot_id, definition.source_assignment_id, conn)
            edges = {}
            for r in self.store.all('triggers', conn):
                if r['robot_id'] == robot_id and r['definition']['type'] == 'task_result' and r['desired_state'] != 'DISABLED':
                    edges.setdefault(r['assignment_id'], set()).add(r['definition']['source_assignment_id'])
            edges.setdefault(assignment, set()).add(definition.source_assignment_id)
            seen = set()
            def visit(node, path):
                if node in path:
                    error(400, '任务结果触发存在循环依赖')
                if node in seen:
                    return
                seen.add(node)
                for source in edges.get(node, ()):
                    visit(source, path | {node})
            visit(assignment, set())
        return a, d

    def register(self, robot_id, request):
        with self.store.tx() as c:
            a, d = self.authorize_definition(robot_id, request.assignment_id, request.definition, c)
            hash = digest(canonical(d))
            row = self.store.get('triggers', request.trigger_id, c)
            if row:
                if row['robot_id'] != robot_id or row['assignment_id'] != a['id']:
                    error(409, 'Trigger 标识已被使用')
                if row['desired_state'] == 'DISABLED':
                    error(409, '已停止的 Trigger 不能重新注册激活')
                if row['definition_hash'] == hash:
                    return self.registration_ack(row)
                if request.base_revision != row['revision']:
                    error(409, 'Trigger 注册基线已过期')
                row['revision'] += 1
                row['control_seq'] += 1
            else:
                if request.base_revision != 0:
                    error(409, '新 Trigger 基线必须为 0')
                semantic = digest(canonical({k: v for k, v in d.items() if k not in ('name', 'reason')}))
                existing = [t for t in self.store.all('triggers', c) if t['assignment_id'] == a['id'] and t.get('semantic_hash') == semantic]
                if existing:
                    if existing[0]['desired_state'] == 'DISABLED':
                        error(409, '相同规则已被用户停用，不能换标识恢复')
                    return self.registration_ack(existing[0])
                if len([t for t in self.store.all('triggers', c) if t['robot_id'] == robot_id and t['desired_state'] != 'DISABLED']) >= self.config.max_triggers_per_robot:
                    error(409, '该员工 Trigger 容量已达部署上限')
                row = {'id': request.trigger_id, 'robot_id': robot_id, 'task_id': a['task_id'], 'assignment_id': a['id'], 'revision': 1, 'control_seq': 1, 'desired_state': 'ENABLED', 'own_state': 'ENABLED', 'reported_state': 'SYNC_PENDING', 'last_fire_at': None, 'last_outcome': None, 'last_sync': stamp(), 'created_at': stamp()}
            row.update(definition=d, definition_hash=hash, semantic_hash=digest(canonical({k: v for k, v in d.items() if k not in ('name', 'reason')})), script_hash=digest(canonical(d['script'])), bundle_hash=digest(canonical({'script': d['script'], 'allowed_tools': a['allowed_tools'], 'allowed_paths': a['allowed_paths'], 'task_revision': a['task_revision']})), authorization_ref=f"{a['id']}:{a['task_revision']}")
            self.store.put('triggers', row['id'], row, c)
            self.store.audit('trigger_registered', {'revision': row['revision'], 'name': d['name']}, conn=c, robot_id=robot_id, task_id=a['task_id'], trigger_id=row['id'])
            return self.registration_ack(row)

    @staticmethod
    def registration_ack(row):
        return {k: row[k] for k in ('revision', 'definition', 'desired_state', 'control_seq')} | {'trigger_id': row['id']}

    def heartbeat(self, robot, request):
        with self.store.tx() as c:
            robot = self.store.get('robots', robot['id'], c)
            if not robot or robot['revoked']:
                error(403, '员工身份已撤销')
            robot.update(last_seen=stamp(), boot_id=request.boot_id, service_instance_id=request.service_instance_id, capabilities=request.capabilities)
            version = request.capabilities.get('agent_version')
            if isinstance(version, str) and len(version) <= 40:
                robot['agent_version'] = version
            self.store.put('robots', robot['id'], robot, c)
            for state in request.trigger_states:
                t = self.store.get('triggers', state.get('trigger_id', ''), c)
                if t and t['robot_id'] == robot['id'] and t['revision'] == state.get('revision') and t['control_seq'] == state.get('control_seq'):
                    reported = state.get('reported_state', 'ERROR')
                    if reported not in ('ENABLED', 'PAUSED', 'DISABLED', 'EXPIRED', 'ERROR', 'SYNC_PENDING', 'PAUSE_REQUESTED', 'STOP_REQUESTED'):
                        continue
                    if t['desired_state'] == 'DISABLED' and reported == 'ENABLED':
                        continue
                    t.update(reported_state=reported, last_sync=stamp())
                    for key in ('last_fire_at', 'last_outcome'):
                        if state.get(key) is not None:
                            t[key] = state[key]
                    self.store.put('triggers', t['id'], t, c)
            # A device treats an omitted assignment as stopped. Never evict a live
            # lease to fit an old stop receipt or to admit a newer task.
            args = (robot['id'],)
            base = "FROM records WHERE kind='assignments' AND json_extract(body,'$.robot_id')=?"
            live = " AND body->>'desired_state' != 'STOPPED'"
            assignments = [json.loads(r[0]) for r in c.execute(
                "SELECT body " + base + live + " ORDER BY rowid LIMIT 200", args)]
            remaining = 200 - len(assignments)
            if remaining:
                assignments += [json.loads(r[0]) for r in c.execute(
                    "SELECT body " + base + " AND body->>'desired_state'='STOPPED' AND body->>'status'='STOP_REQUESTED' ORDER BY rowid LIMIT ?", (*args, remaining))]
            lease_seconds = self.settings(c)['lease_seconds']
            for a in assignments:
                source_id = a.get('depends_on_task_id')
                if source_id and a['desired_state'] != 'STOPPED':
                    parent = self.store.get('tasks', a['task_id'], c)
                    source = self.store.get('tasks', source_id, c)
                    source_assignments = {s['id'] for s in self.store.find('assignments', 'task_id', source_id, c) if source and s['task_revision'] == source['task_revision']}
                    result = next((r for r in self.store.find('results', 'task_id', source_id, c, limit=500) if r.get('assignment_id') in source_assignments and r['data'].get('execution_phase', 'normal') == 'normal'), None)
                    ready = source and source['status'] == 'RUNNING' and result and result['data'].get('outcome') == 'success' and utcnow() - dt(result['received_at']) < timedelta(minutes=5)
                    desired = 'RUNNING' if ready and parent['status'] == 'RUNNING' else 'PAUSED'
                    if a['desired_state'] != desired:
                        a['desired_state'] = desired; a['control_seq'] += 1
                    if ready:
                        a['input_evidence_id'] = result['id']
                        a['dependency_status'] = 'READY'
                    else:
                        a['status'] = 'QUEUED'
                        a['dependency_status'] = 'FAILED' if not source or source['status'] == 'STOPPED' or (result and result['data'].get('outcome') != 'success') else 'WAITING'
                expiry = utcnow() + timedelta(seconds=lease_seconds)
                if a.get('valid_until'):
                    expiry = min(expiry, dt(a['valid_until']))
                if expiry <= utcnow() and a['desired_state'] == 'RUNNING':
                    a['desired_state'] = 'STOPPED'; a['status'] = 'EXPIRED'; a['control_seq'] += 1
                a['lease_until'] = expiry.isoformat() if a['desired_state'] == 'RUNNING' else stamp()
                if a['desired_state'] == 'RUNNING':
                    a['last_active_lease_until'] = a['lease_until']
                self.store.put('assignments', a['id'], a, c)
            ids = json.dumps([a['id'] for a in assignments])
            triggers = [json.loads(r[0]) for r in c.execute("""SELECT body FROM records
                WHERE kind='triggers' AND json_extract(body,'$.robot_id')=? AND body->>'assignment_id' IN (SELECT value FROM json_each(?))
                AND (body->>'desired_state'!='DISABLED' OR body->>'reported_state'!='DISABLED')
                ORDER BY (body->>'desired_state'='DISABLED'), rowid LIMIT 1000""", (robot['id'], ids))]
            commands = []
            for op in self.store.all('reboots', c):
                if op['robot_id'] != robot['id']:
                    continue
                if op['status'] == 'SUBMITTED' and op.get('original_boot_id') and op['original_boot_id'] != request.boot_id and request.capabilities.get('boot_evidence_verified', False):
                    op.update(status='VERIFYING_LOGIN' if op.get('auto_login_once') else 'VERIFIED', new_boot_id=request.boot_id, verified_at=stamp())
                    self.store.put('reboots', op['operation_id'], op, c)
                    sync_reboot_card(self, op, c)
                if op['status'] in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING') and dt(op['expires_at']) <= utcnow():
                    op.update(status='EXPIRED')
                    self.store.delete('reboot_secrets', op['operation_id'], c)
                    self.store.put('reboots', op['operation_id'], op, c)
                    sync_reboot_card(self, op, c)
                if op['status'] == 'PREPARING' and dt(op['expires_at']) > utcnow():
                    op['last_dispatched_at'] = stamp()
                    self.store.put('reboots', op['operation_id'], op, c)
                    commands.append(op)
            payload = {'robot_id': robot['id'], 'issued_at': stamp(), 'expires_at': (utcnow() + timedelta(seconds=60)).isoformat(), 'assignments': assignments, 'triggers': triggers, 'commands': commands}
            if self.agent_hub:
                agent_commands = self.agent_hub.commands(robot, request.capabilities, c)
                if agent_commands is not None:
                    payload['agent_commands'] = agent_commands
            return self.secrets.sign(payload)

    def control_task(self, actor, id, action):
        with self.store.tx() as c:
            task = self.task_for_actor(actor, id, c); self.require_write(actor, task)
            if task.get('archived'):
                error(409, '任务已删除，不能再控制或启动')
            if task.get('plan_mode') == 'command':
                operations = [o for o in self.store.all('reboots', c) if o.get('task_id') == id]
                if action != 'stop':
                    error(409, '单次重启指令不支持周期性暂停或恢复，请重新下发新指令')
                active = [o for o in operations if o['status'] in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING', 'SUBMITTED', 'VERIFYING_LOGIN', 'OUTCOME_UNKNOWN')]
                if any(o.get('last_dispatched_at') or o['status'] not in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING') for o in active):
                    error(409, '重启指令已下发，不能保证停止；请查看设备恢复状态')
                for op in active:
                    op.update(status='CANCELLED', desired_state='CANCEL', cancelled_at=stamp(), cancelled_by=actor['id'])
                    self.store.delete('reboot_secrets', op['operation_id'], c)
                    self.store.put('reboots', op['operation_id'], op, c)
                    sync_reboot_card(self, op, c)
                task = self.store.get('tasks', id, c)
            if action == 'start':
                if task['status'] == 'STOPPED':
                    return self.restart_task(actor, task, c)
                if task['status'] == 'RUNNING':
                    return task
                action = 'resume'
            if action == 'resume':
                self.validate_task_start(actor, task, c)
            if task['status'] == 'STOPPED':
                if action != 'stop':
                    error(409, '已停止任务不能重新启用，请创建新的任务分配')
                return task
            state = {'pause': 'PAUSED', 'resume': 'RUNNING', 'stop': 'STOPPED'}[action]
            task['status'] = state
            self.store.put('tasks', id, task, c)
            for a in self.store.all('assignments', c):
                if a['task_id'] == id and a['task_revision'] == task['task_revision']:
                    if a['desired_state'] == 'STOPPED' and action != 'stop':
                        continue
                    if action == 'stop':
                        a['stop_lease_until'] = a.get('last_active_lease_until') or a.get('lease_until')
                    a['desired_state'] = state; a['control_seq'] += 1
                    a['status'] = {'pause': 'PAUSE_REQUESTED', 'resume': 'DISPATCHED', 'stop': 'STOP_REQUESTED'}[action]
                    self.store.put('assignments', a['id'], a, c)
            for t in self.store.all('triggers', c):
                assignment = self.store.get('assignments', t['assignment_id'], c)
                if t['task_id'] != id or not assignment or assignment['task_revision'] != task['task_revision']:
                    continue
                t['desired_state'] = 'DISABLED' if action == 'stop' or t['own_state'] == 'DISABLED' else ('PAUSED' if action == 'pause' else t['own_state'])
                if action == 'stop':
                    t.setdefault('state_before_task_stop', t['own_state'])
                    t['own_state'] = 'DISABLED'
                t['control_seq'] += 1
                self.store.put('triggers', t['id'], t, c)
            self.store.audit('task_control', {'action': action}, actor['id'], c, task_id=id)
            return task

    def validate_task_start(self, actor, task, conn):
        if task.get('valid_until') and dt(task['valid_until']) <= utcnow():
            error(409, '任务已过有效期，不能启动')
        for id in task['robot_ids']:
            if self.robot_for_actor(actor, id, conn)['revoked']:
                error(409, '任务包含已撤销机器人，不能启动')
        if task.get('depends_on_task_id'):
            source = self.task_for_actor(actor, task['depends_on_task_id'], conn)
            if source.get('archived') or source['status'] == 'STOPPED':
                error(409, '前置任务已停止或删除，请先启动前置任务')

    def restart_task(self, actor, task, conn):
        self.validate_task_start(actor, task, conn)
        for robot_id in task['robot_ids']:
            self.require_assignment_slot(self.robot_for_actor(actor, robot_id, conn), conn)
        old_assignments = [a for a in self.store.find('assignments', 'task_id', task['id'], conn) if a['task_revision'] == task['task_revision']]
        if not old_assignments:
            error(409, '任务没有可启动的执行分配')
        if any(a['status'] != 'STOPPED' and a.get('stop_lease_until') and dt(a['stop_lease_until']) > utcnow() for a in old_assignments):
            error(409, '停止尚未被机器人确认，请等待停止确认或旧租约到期后再启动')
        assignment_ids = {a['id']: uid() for a in old_assignments}
        task.update(status='RUNNING', task_revision=task['task_revision'] + 1, started_at=stamp())
        self.store.put('tasks', task['id'], task, conn)
        for old in old_assignments:
            assignment = {k: task[k] for k in ('prompt', 'plan_mode', 'template', 'allowed_tools', 'allowed_paths', 'interval_seconds', 'valid_until', 'task_revision', 'depends_on_task_id')}
            assignment.update(id=assignment_ids[old['id']], task_id=task['id'], robot_id=old['robot_id'], desired_state='RUNNING', status='DISPATCHED', control_seq=1, planning_attempts=0, repair_count=0, created_at=stamp())
            self.store.put('assignments', assignment['id'], assignment, conn)
        for old in self.store.find('triggers', 'task_id', task['id'], conn):
            if old['assignment_id'] not in assignment_ids:
                continue
            definition = dict(old['definition'])
            source = definition.get('source_assignment_id')
            if source:
                if source in assignment_ids:
                    definition['source_assignment_id'] = assignment_ids[source]
                else:
                    original = self.store.get('assignments', source, conn)
                    if original:
                        source_task = self.store.get('tasks', original['task_id'], conn)
                        current = next((a for a in self.store.find('assignments', 'task_id', original['task_id'], conn) if a['robot_id'] == old['robot_id'] and source_task and a['task_revision'] == source_task['task_revision']), None)
                        if current:
                            definition['source_assignment_id'] = current['id']
            new_id = uid()
            self.register(old['robot_id'], Register(assignment_id=assignment_ids[old['assignment_id']], trigger_id=new_id, base_revision=0, definition=TriggerDefinition.model_validate(definition)))
            trigger = self.store.get('triggers', new_id, conn)
            state = old.get('state_before_task_stop')
            if state is None:
                explicitly_stopped = conn.execute("SELECT 1 FROM records WHERE kind='events' AND json_extract(body,'$.type')='trigger_control' AND json_extract(body,'$.trigger_id')=? AND json_extract(body,'$.data.action')='stop' LIMIT 1", (old['id'],)).fetchone()
                state = 'DISABLED' if explicitly_stopped else 'ENABLED'
            trigger.update(own_state=state, desired_state=state, restarted_from=old['id'])
            self.store.put('triggers', new_id, trigger, conn)
        self.store.audit('task_control', {'action': 'start', 'task_revision': task['task_revision']}, actor['id'], conn, task_id=task['id'])
        return task

    def delete_task(self, actor, id):
        with self.store.tx() as conn:
            task = self.task_for_actor(actor, id, conn); self.require_write(actor, task)
            if task.get('archived'):
                return {'ok': True, 'detail': '任务已删除，历史记录保留'}
            self.control_task(actor, id, 'stop')
            task = self.store.get('tasks', id, conn)
            task.update(archived=True, deleted_at=stamp(), deleted_by=actor['id'])
            self.store.put('tasks', id, task, conn)
            self.store.audit('task_deleted', {}, actor['id'], conn, task_id=id)
        return {'ok': True, 'detail': '任务已停止并从列表删除，历史记录保留'}

    def create_reboot(self, robot_id, reason, authorization_ref, occurrence_id=None, conn=None, *, force_apps_closed=False, task_id=None, assignment_id=None, auto_login_once=False):
        if conn is None:
            with self.store.tx() as c:
                return self.create_reboot(robot_id, reason, authorization_ref, occurrence_id, c, force_apps_closed=force_apps_closed, task_id=task_id, assignment_id=assignment_id, auto_login_once=auto_login_once)
        robot = self.store.get('robots', robot_id, conn)
        if not robot or robot['revoked']:
            error(403, '员工身份已撤销，不能授权重启')
        operations = [o for o in self.store.all('reboots', conn) if o['robot_id'] == robot_id]
        if occurrence_id:
            same = [o for o in operations if occurrence_id in o.get('sources', [])]
            if same:
                return same[0]
        active = [o for o in operations if o['status'] in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING', 'SUBMITTED', 'VERIFYING_LOGIN', 'OUTCOME_UNKNOWN')]
        if active:
            op = active[0]
            if occurrence_id and occurrence_id not in op['sources']:
                op['sources'].append(occurrence_id); self.store.put('reboots', op['operation_id'], op, conn)
            return op
        if not authorization_ref.startswith('human:') and any(dt(o['created_at']) > utcnow() - timedelta(days=1) and o['status'] in ('SUBMITTED', 'VERIFIED') for o in operations):
            error(409, '该员工 24 小时重启预算已用完，需要中台处理')
        seq = max((o['device_control_seq'] for o in operations), default=0) + 1
        op = {'operation_id': uid(), 'robot_id': robot_id, 'device_control_seq': seq, 'authorization_ref': authorization_ref, 'authorized': True, 'execute_at': stamp(), 'expires_at': (utcnow() + timedelta(minutes=5)).isoformat(), 'reason': reason, 'desired_state': 'EXECUTE', 'max_attempts': 1, 'status': 'PREPARING', 'original_boot_id': robot.get('boot_id'), 'sources': [occurrence_id] if occurrence_id else [], 'created_at': stamp()}
        op.update(force_apps_closed=force_apps_closed, task_id=task_id, assignment_id=assignment_id)
        if auto_login_once:
            op.update(status='AWAITING_CONFIGURATION', auto_login_once=True, login_cleanup='NOT_CONFIGURED', desktop_verified=False, auto_login_reason=robot.get('capabilities', {}).get('auto_login_reason'), expires_at=(utcnow() + timedelta(minutes=15)).isoformat())
        elif not force_apps_closed and authorization_ref.startswith('human:') and robot.get('capabilities', {}).get('reboot_available') is True and robot.get('capabilities', {}).get('reboot_unattended_supported') is False:
            op.update(status='AWAITING_CONFIRMATION', authorized=False, expires_at=(utcnow() + timedelta(minutes=15)).isoformat())
        self.store.put('reboots', op['operation_id'], op, conn)
        self.store.audit('reboot_authorized', {'operation_id': op['operation_id'], 'reason': reason}, conn=conn, robot_id=robot_id, task_id=task_id, assignment_id=assignment_id)
        return op

    def ingest_event(self, robot, request):
        with self.store.tx() as c:
            key = f"{robot['id']}:{request.event_id}"
            if self.store.get('event_ids', key, c):
                return {'accepted': True, 'duplicate': True}
            a = self.assignment(robot['id'], request.assignment_id, c) if request.assignment_id else None
            t = self.store.get('triggers', request.trigger_id, c) if request.trigger_id else None
            if request.trigger_id and (not t or t['robot_id'] != robot['id'] or (a and t['assignment_id'] != a['id'])):
                error(404, 'Trigger 关联不属于本员工分配')
            if t and not a:
                a = self.assignment(robot['id'], t['assignment_id'], c)
            row = {'id': uid(), 'event_id': request.event_id, 'robot_id': robot['id'], 'assignment_id': a['id'] if a else None, 'task_id': a['task_id'] if a else None, 'trigger_id': t['id'] if t else None, 'occurrence_id': request.occurrence_id, 'type': request.type, 'data': request.data, 'created_at': stamp(), 'received_at': stamp()}
            if request.type == 'execution_result':
                if not a or not t or not request.occurrence_id:
                    error(400, '执行结果需要任务、Trigger 和触发标识')
                if request.data.get('outcome') not in ('success', 'error', 'outcome_unknown'):
                    error(400, '执行结果状态无效')
                occurrence_key = f"{robot['id']}:{request.occurrence_id}"
                previous = self.store.get('occurrence_results', occurrence_key, c)
                if previous:
                    self.store.put('event_ids', key, {'id': key}, c)
                    return {'accepted': True, 'duplicate': True}
                tool_results = request.data.get('tool_results', [])
                if not isinstance(tool_results, list) or not all(isinstance(r, dict) and isinstance(r.get('data', {}), dict) for r in tool_results):
                    error(400, '工具结果必须是结构化记录列表')
                for result in tool_results:
                    if result.get('tool') not in a['allowed_tools']:
                        error(403, '结果工具不在父任务范围')
                    if result.get('tool') == 'cpu.sample':
                        value = result.get('data', {}).get('value')
                        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 100:
                            error(400, 'CPU 结果超出真实指标范围')
                self.store.put('occurrence_results', occurrence_key, {'id': occurrence_key, 'result_id': row['id']}, c)
                self.store.put('results', row['id'], row, c)
                if t:
                    t.update(last_outcome=request.data['outcome'], last_sync=stamp())
                    self.store.put('triggers', t['id'], t, c)
            if request.type == 'task_state' and a and a.get('plan_mode') != 'command' and request.data.get('control_seq') == a['control_seq']:
                allowed = {'ACCEPTED', 'QUEUED', 'PREPARING', 'RUNNING', 'REPAIRING', 'ERROR', 'FAILED', 'NEEDS_CENTRAL_ACTION', 'DEGRADED', 'COMPLETED'} if a['desired_state'] == 'RUNNING' else ({'PAUSED'} if a['desired_state'] == 'PAUSED' else {'STOPPED'})
                status = request.data.get('status')
                if status in allowed:
                    a['status'] = status; self.store.put('assignments', a['id'], a, c)
                    if status == 'NEEDS_CENTRAL_ACTION':
                        self._approval(a, request.data.get('reason', '需中台处理'), c)
            if request.type == 'trigger_fired' and t:
                t.update(last_fire_at=stamp(), last_sync=stamp()); self.store.put('triggers', t['id'], t, c)
            self.operations.event(robot, a, t, request, c)
            if request.type == 'reboot_state':
                op = self.store.get('reboots', request.data.get('operation_id', ''), c)
                if not op or op['robot_id'] != robot['id'] or op['device_control_seq'] != request.data.get('device_control_seq'):
                    error(404, '电脑重启操作关联不匹配')
                if op['status'] == 'AWAITING_CONFIRMATION' or op.get('authorized') is False:
                    error(409, '重启尚未获中台确认，设备不能推进执行状态')
                status = request.data.get('status')
                if status not in ('PREPARING', 'SUBMITTED', 'VERIFYING_LOGIN', 'OUTCOME_UNKNOWN', 'FAILED', 'CANCELLED', 'VERIFIED', 'EXPIRED'):
                    error(400, '重启状态无效')
                if status == 'VERIFIED' and not (robot.get('boot_id') != op.get('original_boot_id') and robot.get('capabilities', {}).get('boot_evidence_verified', False)):
                    error(400, '没有可信新系统启动证据')
                if status == 'VERIFIED' and op.get('auto_login_once') and not (request.data.get('desktop_verified') is True and request.data.get('login_cleanup') == 'CLEARED'):
                    error(400, '自动登录需要目标桌面与凭据清理证据，重启成功不代表已进入桌面')
                if op['status'] not in ('VERIFIED', 'FAILED', 'CANCELLED', 'EXPIRED'):
                    if op['status'] == 'VERIFYING_LOGIN' and status in ('PREPARING', 'SUBMITTED', 'OUTCOME_UNKNOWN'):
                        status = 'VERIFYING_LOGIN'
                    op.update(status=status, last_report=stamp(), error=request.data.get('error'))
                    for field in ('new_boot_id', 'submitted_at', 'login_cleanup', 'desktop_verified'):
                        if request.data.get(field) is not None:
                            op[field] = request.data[field]
                    if status in ('FAILED', 'CANCELLED', 'VERIFIED', 'EXPIRED'):
                        self.store.delete('reboot_secrets', op['operation_id'], c)
                    self.store.put('reboots', op['operation_id'], op, c)
                    sync_reboot_card(self, op, c)
                elif op['status'] == 'FAILED' and op.get('auto_login_once') and request.data.get('login_cleanup') == 'CLEARED':
                    op['login_cleanup'] = 'CLEARED'
                    self.store.put('reboots', op['operation_id'], op, c)
                    sync_reboot_card(self, op, c)
                row.update(task_id=op.get('task_id'), assignment_id=op.get('assignment_id'))
            self.store.put('events', row['id'], row, c)
            self.store.put('event_ids', key, {'id': key}, c)
            return {'accepted': True, 'duplicate': False}

    def _approval(self, assignment, reason, conn):
        id = assignment['id']
        old = self.store.get('approvals', id, conn)
        if old and old['status'] == 'PENDING':
            return
        self.store.put('approvals', id, {'id': id, 'title': '任务需要中台处理', 'robot_id': assignment['robot_id'], 'assignment_id': id, 'task_id': assignment['task_id'], 'task_revision': assignment['task_revision'], 'control_seq': assignment['control_seq'], 'reason': str(reason)[:2000], 'status': 'PENDING', 'created_at': stamp()}, conn)
