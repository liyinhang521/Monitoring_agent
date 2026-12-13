from datetime import timedelta
from contextlib import asynccontextmanager
from pathlib import Path
import json
import secrets
import threading
import time
from pydantic import ValidationError

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .models import RebootRequest, RebootLoginRequest, RebootConfirmation, RobotProfile, RobotRename, AgentToolResult, TaskControl
from .agent_hub import AgentHub, MENTION
from .reboot_commands import create_reboot_card, parse_reboot_message, sync_reboot_card, redact_chat_credentials, command_summary
from .reboot_login import configure_login, claim_login_secret
from .models import ChatRequest, Control, Credentials, Enroll, EnrollmentToken, Event, Heartbeat, ModelSettings, PlanRequest, Register, TaskCreate, TriggerDefinition, TriggerUpdate, UserCreate
from .platform import Platform, dt, error
from .history import read_history
from .security import digest, password_hash, password_ok
from .store import stamp, uid, utcnow


def create_app(config: Settings | None = None):
    config = config or Settings()
    platform = Platform(config)
    store = platform.store
    # Remove labeled passwords left in old chat records before they can enter model history.
    def scrub(value):
        if isinstance(value, str):
            return redact_chat_credentials(value)
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, dict):
            return {key: scrub(item) for key, item in value.items()}
        return value
    with store.tx() as c:
        for kind in ('conversations', 'agent_runs', 'tasks', 'reboots', 'events', 'results'):
            cursor = 0
            while True:
                rows = c.execute('SELECT rowid,body FROM records WHERE kind=? AND rowid>? ORDER BY rowid LIMIT 500', (kind, cursor)).fetchall()
                if not rows:
                    break
                for rowid, body in rows:
                    cursor = rowid
                    row = json.loads(body)
                    clean = scrub(row)
                    if clean != row:
                        store.put(kind, row.get('id') or row.get('operation_id'), clean, c)
    @asynccontextmanager
    async def lifespan(app):
        platform.operations.start()
        try:
            yield
        finally:
            platform.operations.stop()

    app = FastAPI(title='内网多 Agent 协作平台', version=config.version, docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.platform = platform
    @app.exception_handler(RequestValidationError)
    async def safe_validation(request, exc):
        return JSONResponse({'detail': [{'loc': e['loc'], 'msg': e['msg'], 'type': e['type']} for e in exc.errors()]}, status_code=422)
    limits = {}
    rate_lock = threading.Lock()

    def throttle(key, maximum, window=60):
        now = time.monotonic()
        with rate_lock:
            if len(limits) > 4096:
                for k in list(limits):
                    if limits[k][0] + window < now:
                        del limits[k]
            start, n = limits.get(key, (now, 0))
            if now - start >= window:
                start, n = now, 0
            if n >= maximum:
                error(429, '请求过于频繁，请稍后重试')
            limits[key] = (start, n + 1)

    @app.middleware('http')
    async def boundaries(request, call_next):
        if request.url.path.startswith(('/api/', '/agent/')):
            host = request.client.host if request.client else ''
            if request.url.scheme != 'https' and not (config.allow_loopback_http and host in ('127.0.0.1', '::1', 'localhost', 'testclient')):
                return JSONResponse({'detail': '需要 HTTPS；开发模式只允许本机 HTTP'}, status_code=403)
            if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
                origin = request.headers.get('origin')
                trusted = {f'{request.url.scheme}://{request.headers.get("host")}', 'http://localhost:5173', 'http://127.0.0.1:5173'} if config.allow_loopback_http else {f'{request.url.scheme}://{request.headers.get("host")}'}
                if request.url.path.startswith('/api/') and origin and origin not in trusted:
                    return JSONResponse({'detail': '请求来源不受信任'}, status_code=403)
                if 'application/json' not in request.headers.get('content-type', ''):
                    return JSONResponse({'detail': '请求必须为 JSON'}, status_code=415)
                length = 0; chunks = []
                async for chunk in request.stream():
                    length += len(chunk)
                    if length > config.max_request_bytes:
                        return JSONResponse({'detail': '请求超出大小限制'}, status_code=413)
                    chunks.append(chunk)
                request._body = b''.join(chunks)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        if request.url.path.startswith(('/api/', '/agent/')):
            response.headers['Cache-Control'] = 'no-store'
        return response

    def actor(request: Request):
        token = request.cookies.get('platform_session')
        session = store.get('sessions', digest(token)) if token else None
        if not session or dt(session['expires_at']) <= utcnow():
            error(401, '请先登录')
        user = store.get('users', session['user_id'])
        if not user or user.get('disabled'):
            error(401, '会话已失效')
        return {k: user[k] for k in ('id', 'username', 'role', 'groups')}

    def robot(request: Request):
        authorization = request.headers.get('authorization', '')
        if not authorization.startswith('Bearer '):
            error(401, '缺少员工设备凭证')
        token_hash = digest(authorization[7:])
        devices = store.find('robots', 'token_hash', token_hash, limit=1)
        if not devices:
            error(401, '员工设备凭证无效')
        if devices[0]['revoked']:
            error(403, '员工身份已撤销')
        return devices[0]

    def login_cookie(user_id, response, conn):
        token = secrets.token_urlsafe(48)
        store.put('sessions', digest(token), {'id': digest(token), 'user_id': user_id, 'expires_at': (utcnow() + timedelta(hours=8)).isoformat()}, conn)
        response.set_cookie('platform_session', token, httponly=True, secure=not config.allow_loopback_http, samesite='strict', max_age=28800, path='/')

    @app.get('/health')
    def health():
        return {'ok': True, 'version': config.version}

    @app.get('/api/bootstrap')
    def bootstrap():
        return {'initialized': bool(store.all('users')), 'version': config.version, 'model_configured': platform.public_settings()['model_configured']}

    @app.post('/api/setup')
    def setup(body: Credentials, request: Request, response: Response):
        if request.client and request.client.host not in ('127.0.0.1', '::1', 'localhost', 'testclient'):
            error(403, '首次初始化只允许在中台服务器本机完成')
        throttle(('setup', request.client.host), 5)
        with store.tx() as c:
            if store.all('users', c):
                error(409, '管理员已初始化')
            id = uid()
            user = {'id': id, 'username': body.username, 'role': 'admin', 'groups': [], 'password_hash': password_hash(body.password), 'disabled': False, 'created_at': stamp()}
            store.put('users', id, user, c)
            login_cookie(id, response, c)
            store.audit('admin_initialized', {}, id, c)
        return {'id': id, 'username': user['username'], 'role': 'admin', 'groups': []}

    @app.post('/api/login')
    def login(body: Credentials, request: Request, response: Response):
        throttle(('login', request.client.host), 8)
        users = [u for u in store.all('users') if u['username'] == body.username and not u['disabled']]
        if not users or not password_ok(body.password, users[0]['password_hash']):
            error(401, '用户名或密码错误')
        with store.tx() as c:
            login_cookie(users[0]['id'], response, c)
            store.audit('login', {}, users[0]['id'], c)
        return {k: users[0][k] for k in ('id', 'username', 'role', 'groups')}

    @app.get('/api/me')
    def me(user=Depends(actor)):
        return user

    @app.post('/api/logout')
    def logout(request: Request, response: Response, user=Depends(actor)):
        with store.tx() as c:
            store.delete('sessions', digest(request.cookies['platform_session']), c)
        response.delete_cookie('platform_session', path='/')
        return {'ok': True}

    @app.get('/api/robots')
    def robots(user=Depends(actor)):
        return [platform.public_robot(r) | {'profile': platform.agent_hub.profile(r)} for r in platform.visible_robots(user)]

    @app.put('/api/robots/{id}/profile')
    def configure_robot(id: str, body: RobotProfile, user=Depends(actor)):
        return platform.agent_hub.save_profile(user, id, body)

    @app.put('/api/robots/{id}/name')
    def rename_robot(id: str, body: RobotRename, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可重命名机器人')
        with store.tx() as c:
            robot = platform.robot_for_actor(user, id, c)
            if robot['revoked']:
                error(409, '已撤销机器人不能重命名')
            old_name = robot['name']
            if old_name != body.name:
                robot['name'] = body.name
                store.put('robots', id, robot, c)
                store.audit('robot_renamed', {'old_name': old_name, 'name': body.name}, user['id'], c, robot_id=id)
            profile = platform.agent_hub.profile(robot, c)
        return platform.public_robot(robot) | {'profile': profile}

    @app.get('/api/users')
    def users(user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '需要管理员权限')
        return [{k: u.get(k) for k in ('id', 'username', 'role', 'groups', 'disabled')} for u in store.all('users')]

    @app.post('/api/users')
    def create_user(body: UserCreate, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '需要管理员权限')
        with store.tx() as c:
            if any(u['username'] == body.username for u in store.all('users', c)):
                error(409, '用户名已存在')
            id = uid()
            row = {'id': id, 'username': body.username, 'role': body.role, 'groups': body.groups, 'disabled': False, 'password_hash': password_hash(body.password), 'created_at': stamp()}
            store.put('users', id, row, c)
            store.audit('user_created', {'username': body.username, 'role': body.role, 'groups': body.groups}, user['id'], c)
        return {k: row[k] for k in ('id', 'username', 'role', 'groups', 'disabled')}

    @app.post('/api/users/{id}/disable')
    def disable_user(id: str, user=Depends(actor)):
        if user['role'] != 'admin' or id == user['id']:
            error(403, '需要管理员权限，且不能禁用当前管理员')
        with store.tx() as c:
            target = store.get('users', id, c)
            if not target:
                error(404, '用户不存在')
            target['disabled'] = True; store.put('users', id, target, c)
            store.audit('user_disabled', {'user_id': id}, user['id'], c)
        return {'ok': True}

    @app.post('/api/enrollment-tokens')
    def enrollment(body: EnrollmentToken, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可创建员工注册凭证')
        token = secrets.token_urlsafe(48)
        expiry = (utcnow() + timedelta(hours=1)).isoformat()
        with store.tx() as c:
            store.put('enrollments', digest(token), {'id': digest(token), 'expires_at': expiry, 'group_name': body.group_name, 'used': False}, c)
            store.audit('enrollment_created', {'group_name': body.group_name, 'expires_at': expiry}, user['id'], c)
        return {'token': token, 'expires_at': expiry}

    @app.post('/agent/enroll')
    def enroll(body: Enroll, request: Request):
        throttle(('enroll', request.client.host), 20)
        with store.tx() as c:
            challenge = store.get('enrollments', digest(body.enrollment_token), c)
            if not challenge or challenge['used'] or dt(challenge['expires_at']) <= utcnow():
                error(403, '注册凭证无效、已使用或已到期')
            id = uid(); token = secrets.token_urlsafe(48)
            store.put('robots', id, {'id': id, 'name': body.name, 'hostname': body.hostname, 'os_version': body.os_version, 'agent_version': body.agent_version, 'capabilities': body.capabilities, 'group_name': challenge['group_name'], 'token_hash': digest(token), 'revoked': False, 'last_seen': stamp(), 'created_at': stamp()}, c)
            challenge['used'] = True; store.put('enrollments', challenge['id'], challenge, c)
            store.audit('robot_enrolled', {'hostname': body.hostname}, conn=c, robot_id=id)
        return {'robot_id': id, 'device_token': token, 'signing_public_key': platform.secrets.public, 'protocol_version': 1}

    @app.post('/api/robots/{id}/revoke')
    def revoke(id: str, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可撤销员工')
        with store.tx() as c:
            r = platform.robot_for_actor(user, id, c); r['revoked'] = True
            store.put('robots', id, r, c)
            for a in store.all('assignments', c):
                if a['robot_id'] == id:
                    a.update(desired_state='STOPPED', status='REVOKED', control_seq=a['control_seq'] + 1)
                    store.put('assignments', a['id'], a, c)
            for t in store.all('triggers', c):
                if t['robot_id'] == id:
                    t.update(desired_state='DISABLED', own_state='DISABLED', control_seq=t['control_seq'] + 1)
                    store.put('triggers', t['id'], t, c)
            store.audit('robot_revoked', {}, user['id'], c, robot_id=id)
        return {'ok': True, 'detail': '已撤销；离线员工最迟按现有租约到期停止'}

    @app.post('/api/robots/{id}/restore')
    def restore(id: str, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可恢复机器人绑定')
        with store.tx() as c:
            r = platform.robot_for_actor(user, id, c)
            if not r.get('revoked'):
                error(409, '该机器人未被撤销，无需恢复')
            r.update(revoked=False, restored_at=stamp())
            store.put('robots', id, r, c)
            store.audit('robot_restored', {}, user['id'], c, robot_id=id)
        return platform.public_robot(r)

    @app.get('/api/tasks')
    def tasks(user=Depends(actor)):
        visible = {r['id'] for r in platform.visible_robots(user)}
        rows = [t for t in store.all('tasks') if set(t['robot_ids']) <= visible and not t.get('archived')]
        assignments = store.all('assignments')
        return [t | {'assignments': [a for a in assignments if a['task_id'] == t['id'] and a['task_revision'] == t['task_revision']]} for t in rows]

    @app.post('/api/tasks')
    def create_task(body: TaskCreate, user=Depends(actor)):
        if set(body.allowed_tools) == {'computer.reboot'}:
            if body.depends_on_task_id:
                error(400, '单次重启指令需要即时明确下发，不能使用持续任务前置依赖')
            if body.valid_until and body.valid_until <= utcnow():
                error(400, '任务有效期已到期')
            command = parse_reboot_message(body.prompt) or {}
            return create_reboot_card(platform, user, body.robot_ids, body.prompt, body.force_apps_closed, body.request_id, body.title, auto_login_once=command.get('auto_login_once', False))
        if body.force_apps_closed:
            error(400, '强制重启需要独立的单次重启卡片')
        platform.require_write(user)
        if 'computer.reboot' in body.allowed_tools and user['role'] not in ('admin', 'approver'):
            error(403, '整机重启预授权需要管理员或审批角色')
        if body.valid_until and body.valid_until <= utcnow():
            error(400, '任务有效期已到期')
        with store.tx() as c:
            request_key = digest(json.dumps([user['id'], body.request_id])) if body.request_id else None
            signature = digest(body.model_dump_json()) if request_key else None
            previous = store.get('task_requests', request_key, c) if request_key else None
            if previous:
                if previous['signature'] != signature:
                    error(409, '同一请求标识不能对应不同的任务')
                saved = platform.task_for_actor(user, previous['task_id'], c)
                return saved | {'assignments': store.find('assignments', 'task_id', saved['id'], c)}
            if body.depends_on_task_id:
                source = platform.task_for_actor(user, body.depends_on_task_id, c)
                if source['status'] == 'STOPPED':
                    error(409, '前置任务已经停止')
            for id in body.robot_ids:
                r = platform.robot_for_actor(user, id, c)
                if r['revoked']:
                    error(409, '不能给已撤销员工下发任务')
                platform.require_assignment_slot(r, c)
            id = uid()
            row = body.model_dump(mode='json') | {'id': id, 'status': 'RUNNING', 'created_at': stamp(), 'created_by': user['id'], 'task_revision': 1}
            store.put('tasks', id, row, c)
            if request_key:
                store.put('task_requests', request_key, {'task_id': id, 'signature': signature}, c)
            assignments = []
            for robot_id in body.robot_ids:
                assignment_id = uid()
                a = {k: row[k] for k in ('prompt', 'plan_mode', 'template', 'allowed_tools', 'allowed_paths', 'interval_seconds', 'valid_until', 'task_revision', 'depends_on_task_id')}
                a.update(id=assignment_id, task_id=id, robot_id=robot_id, desired_state='RUNNING', status='DISPATCHED', control_seq=1, planning_attempts=0, repair_count=0, created_at=stamp())
                store.put('assignments', assignment_id, a, c); assignments.append(a)
            store.audit('task_created', {'title': body.title, 'allowed_tools': body.allowed_tools}, user['id'], c, task_id=id)
        return row | {'assignments': assignments}

    @app.post('/api/tasks/{id}/archive')
    def archive_task(id: str, user=Depends(actor)):
        return platform.delete_task(user, id)

    @app.post('/api/tasks/{id}/delete')
    def delete_task(id: str, user=Depends(actor)):
        return platform.delete_task(user, id)

    @app.post('/api/tasks/{id}/control')
    def task_control(id: str, body: TaskControl, user=Depends(actor)):
        return platform.control_task(user, id, body.action)

    @app.get('/api/tasks/{id}/results')
    def task_results(id: str, robot_id: str | None = None, limit: int = Query(500, ge=1, le=500), user=Depends(actor)):
        with store.tx() as c:
            task = platform.task_for_actor(user, id, c)
            if robot_id and robot_id not in task['robot_ids']:
                error(404, '此机器人未参与该任务')
            cutoff = (utcnow() - timedelta(days=platform.settings(c)['data_retention_days'])).isoformat()
            sql = """SELECT body FROM records WHERE kind='results' AND json_extract(body,'$.task_id')=?
                     AND json_extract(body,'$.received_at')>=?"""
            args = [id, cutoff]
            if robot_id:
                sql += " AND json_extract(body,'$.robot_id')=?"
                args.append(robot_id)
            return [json.loads(r[0]) for r in c.execute(sql + " ORDER BY json_extract(body,'$.received_at') DESC,rowid DESC LIMIT ?", (*args, limit))]

    @app.get('/api/history')
    def history(before: int | None = Query(None, gt=0, le=9223372036854775807), limit: int = Query(30, ge=1, le=100),
                task_id: str | None = None, robot_id: str | None = None, occurrence_id: str | None = None, user=Depends(actor)):
        with store.tx() as c:
            return read_history(platform, user, before=before, limit=limit, task_id=task_id,
                                robot_id=robot_id, occurrence_id=occurrence_id, conn=c)

    @app.get('/api/history/{key}')
    def history_detail(key: str, user=Depends(actor)):
        with store.tx() as c:
            return read_history(platform, user, record_id=key, limit=1, conn=c)

    @app.get('/api/triggers')
    def triggers(user=Depends(actor)):
        visible = {r['id'] for r in platform.visible_robots(user)}
        return [t for t in store.all('triggers') if t['robot_id'] in visible]

    @app.post('/api/triggers/{id}/control')
    def trigger_control(id: str, body: Control, user=Depends(actor)):
        with store.tx() as c:
            t = store.get('triggers', id, c)
            if not t:
                error(404, 'Trigger 不存在')
            task = platform.task_for_actor(user, t['task_id'], c); platform.require_write(user, task)
            if t['own_state'] == 'DISABLED' or task['status'] == 'STOPPED':
                if body.action != 'stop':
                    error(409, '已停止规则不可自动恢复')
                return t
            t['own_state'] = {'pause': 'PAUSED', 'resume': 'ENABLED', 'stop': 'DISABLED'}[body.action]
            t['desired_state'] = 'PAUSED' if task['status'] == 'PAUSED' and body.action != 'stop' else t['own_state']
            t['control_seq'] += 1
            store.put('triggers', id, t, c)
            store.audit('trigger_control', {'action': body.action}, user['id'], c, trigger_id=id, task_id=task['id'], robot_id=t['robot_id'])
        return t

    @app.put('/api/triggers/{id}')
    def edit_trigger(id: str, body: TriggerUpdate, user=Depends(actor)):
        with store.tx() as c:
            t = store.get('triggers', id, c)
            if not t:
                error(404, 'Trigger 不存在')
            task = platform.task_for_actor(user, t['task_id'], c); platform.require_write(user, task)
            request = Register(assignment_id=t['assignment_id'], trigger_id=id, base_revision=body.base_revision, definition=body.definition)
        return platform.register(t['robot_id'], request)

    @app.post('/agent/heartbeat')
    def heartbeat(body: Heartbeat, device=Depends(robot)):
        snapshot = platform.heartbeat(device, body)
        platform.agent_hub.pump(device['id'])
        return snapshot

    @app.post('/agent/triggers/register')
    def register_trigger(body: Register, device=Depends(robot)):
        return platform.register(device['id'], body)

    @app.post('/agent/events')
    def agent_event(body: Event, device=Depends(robot)):
        return platform.ingest_event(device, body)

    @app.get('/api/events')
    def events(user=Depends(actor)):
        visible = {r['id'] for r in platform.visible_robots(user)}
        return [e for e in store.all('events') if (e.get('robot_id') in visible or (not e.get('robot_id') and (user['role'] == 'admin' or e.get('actor') == user['id'])))][:500]

    def alert_summary(row, visible, conn):
        device = store.get('robots', row.get('robot_id'), conn) if row.get('robot_id') else None
        task, _, _ = platform.operations.monitor_links(row, conn)
        task_visible = task and set(task['robot_ids']) <= visible
        return row | {'robot_name': (device or {}).get('hostname') or (device or {}).get('name') or '中台',
                      'task_title': task['title'] if task_visible else None}

    @app.get('/api/alerts')
    def alerts(user=Depends(actor)):
        with store.tx() as c:
            visible = {r['id'] for r in platform.visible_robots(user, c)}
            return [alert_summary(a, visible, c) for a in store.all('alerts', c)
                    if a.get('robot_id') in visible or (not a.get('robot_id') and (user['role'] == 'admin' or a.get('owner_id') == user['id']))]

    @app.get('/api/alerts/{id}')
    def alert_details(id: str, user=Depends(actor)):
        with store.tx() as c:
            visible = {r['id'] for r in platform.visible_robots(user, c)}
            a = store.get('alerts', id, c)
            if not a or not (a.get('robot_id') in visible or not a.get('robot_id') and (user['role'] == 'admin' or a.get('owner_id') == user['id'])):
                error(404, '未找到可访问的警告')
            device = store.get('robots', a.get('robot_id'), c) if a.get('robot_id') else None
            robot_info = None
            if device:
                public = platform.public_robot(device)
                robot_info = {k: public.get(k) for k in ('id', 'hostname', 'status', 'last_seen', 'agent_version')}
            task, assignment, trigger = platform.operations.monitor_links(a, c)
            rules, results = [], []
            if task and set(task['robot_ids']) <= visible:
                task = {k: task.get(k) for k in ('id', 'title', 'prompt', 'status', 'plan_mode', 'interval_seconds', 'created_at')}
                if assignment:
                    rules = [r for r in store.find('triggers', 'assignment_id', assignment['id'], c)
                             if r.get('robot_id') == a.get('robot_id') and (not trigger or r['id'] == trigger['id'])]
                    results = [r for r in store.find('results', 'assignment_id', assignment['id'], c)
                               if r.get('robot_id') == a.get('robot_id') and (not trigger or r.get('trigger_id') == trigger['id'])]
                    assignment = {k: assignment.get(k) for k in ('id', 'status', 'desired_state')}
                else:
                    results = [r for r in store.find('results', 'task_id', task['id'], c) if r.get('robot_id') == a.get('robot_id')]
            else:
                task, assignment = None, None
            results = sorted(results, key=lambda r: r.get('received_at', r.get('created_at', '')), reverse=True)[:5]
            run = store.get('agent_runs', a.get('run_id'), c) if a.get('run_id') else None
            own_run = run if run and run.get('user_id') == user['id'] else None
            return {'alert': alert_summary(a, visible, c), 'robot': robot_info,
                    'monitor': {'task': task, 'assignment': assignment, 'triggers': rules}, 'results': results,
                    'conversation_id': (own_run or {}).get('conversation_id'), 'request': (own_run or {}).get('prompt')}

    @app.post('/api/alerts/{id}/ack')
    def acknowledge(id: str, user=Depends(actor)):
        platform.require_write(user)
        with store.tx() as c:
            a = store.get('alerts', id, c)
            if not a:
                error(404, '告警不存在')
            if a.get('robot_id'):
                platform.robot_for_actor(user, a['robot_id'], c)
            elif user['role'] != 'admin' and a.get('owner_id') != user['id']:
                error(404, '告警不存在')
            a.update(acknowledged=True, acknowledged_by=user['id'], acknowledged_at=stamp())
            store.put('alerts', id, a, c)
        return a

    @app.delete('/api/alerts/{id}')
    def delete_alert(id: str, user=Depends(actor)):
        platform.require_write(user)
        with store.tx() as c:
            a = store.get('alerts', id, c)
            if not a:
                error(404, '告警不存在')
            if a.get('robot_id'):
                platform.robot_for_actor(user, a['robot_id'], c)
            elif user['role'] != 'admin' and a.get('owner_id') != user['id']:
                error(404, '告警不存在')
            if not a.get('acknowledged') and a.get('status') not in ('RESOLVED', 'CLOSED'):
                error(409, '警告尚未确认或恢复，不能删除')
            store.delete('alerts', id, c)
            store.audit('alert_deleted', {'status': a.get('status'), 'type': a.get('type'), 'acknowledged': bool(a.get('acknowledged'))}, user['id'], c, robot_id=a.get('robot_id'))
        return {'id': id, 'deleted': True}

    @app.get('/api/approvals')
    def approvals(user=Depends(actor)):
        visible = {r['id'] for r in platform.visible_robots(user)}
        return [a for a in store.all('approvals') if a.get('robot_id') in visible or (not a.get('robot_id') and (user['role'] == 'admin' or a.get('user_id') == user['id']))]

    @app.post('/api/approvals/{id}/decision')
    def approval_decision(id: str, body: dict, user=Depends(actor)):
        if user['role'] not in ('admin', 'approver'):
            error(403, '需要中台审批角色')
        if body.get('decision') not in ('approve', 'reject'):
            error(400, '审批决定无效')
        with store.tx() as c:
            row = store.get('approvals', id, c)
            if not row or row['status'] != 'PENDING':
                error(409, '申请不存在或已经处理')
            if row.get('kind') == 'agent_run':
                if row.get('robot_id'):
                    platform.robot_for_actor(user, row['robot_id'], c)
                elif user['role'] != 'admin' and row.get('user_id') != user['id']:
                    error(404, '申请不存在')
                platform.agent_hub.approval(user, row, body['decision'], c)
        if row.get('kind') == 'agent_run':
            if body['decision'] == 'approve':
                platform.agent_hub.schedule(row['run_id'])
            return row
        with store.tx() as c:
            row = store.get('approvals', id, c)
            if not row or row['status'] != 'PENDING':
                error(409, '申请不存在或已经处理')
            platform.robot_for_actor(user, row['robot_id'], c)
            a = platform.assignment(row['robot_id'], row['assignment_id'], c)
            if a['desired_state'] == 'STOPPED' or a['task_revision'] != row['task_revision'] or a['control_seq'] != row['control_seq']:
                error(409, '任务或权限版本已变化，请重新处理')
            row.update(status='APPROVED' if body['decision'] == 'approve' else 'REJECTED', decided_by=user['id'], decided_at=stamp())
            store.put('approvals', id, row, c)
            a.update(control_seq=a['control_seq'] + 1, status='PREPARING' if body['decision'] == 'approve' else 'STOPPED')
            if body['decision'] == 'reject':
                a['desired_state'] = 'STOPPED'
                for trigger in store.find('triggers', 'assignment_id', a['id'], c):
                    trigger.update(desired_state='DISABLED', own_state='DISABLED', control_seq=trigger['control_seq'] + 1)
                    store.put('triggers', trigger['id'], trigger, c)
            else:
                a.update(repair_count=0, planning_attempts=0)
            store.put('assignments', a['id'], a, c)
            store.audit('approval_decision', {'decision': body['decision']}, user['id'], c, task_id=a['task_id'], robot_id=a['robot_id'])
        return row

    @app.get('/api/overview')
    def overview(include_events: bool = True, user=Depends(actor)):
        robots_visible = robots(user); tasks_visible = tasks(user); triggers_visible = triggers(user); alerts_visible = alerts(user); approvals_visible = approvals(user)
        return {'robots': len(robots_visible), 'tasks': len(tasks_visible), 'triggers': len(triggers_visible), 'alerts': len([a for a in alerts_visible if a['status'] not in ('RESOLVED', 'CLOSED')]), 'pending_approvals': len([a for a in approvals_visible if a['status'] == 'PENDING']), 'recent_events': events(user)[:20] if include_events else [], 'model_configured': platform.public_settings()['model_configured']}

    @app.get('/api/settings')
    def settings(user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可查看平台设置')
        return platform.public_settings()

    @app.put('/api/settings')
    def save_settings(body: ModelSettings, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可修改平台设置')
        platform.validate_model_url(body.model_base_url)
        with store.tx() as c:
            old = platform.settings(c)
            row = old | body.model_dump(exclude_unset=True, exclude={'model_api_key', 'smtp_password'}) | {'id': 'main', 'model_key_encrypted': old['model_key_encrypted']}
            if 'central_instruction' not in body.model_fields_set:
                row['central_instruction'] = old.get('central_instruction', body.central_instruction)
            if body.model_api_key is not None and body.model_api_key:
                row['model_key_encrypted'] = platform.secrets.encrypt(body.model_api_key)
            if body.smtp_password:
                row['smtp_password_encrypted'] = platform.secrets.encrypt(body.smtp_password)
            try:
                ModelSettings.model_validate({k: row[k] for k in ModelSettings.model_fields if k in row})
            except ValidationError:
                error(422, '监控或邮件设置不完整，请检查邮件地址与连接参数')
            store.put('settings', 'main', row, c)
            if row['data_retention_days'] != old['data_retention_days']:
                platform.operations.last_prune = None
            store.audit('settings_updated', {'model_name': body.model_name, 'model_host': body.model_base_url}, user['id'], c)
        return platform.public_settings()

    @app.get('/api/notifications')
    def notifications(user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可查看邮件发送记录')
        return [{k: r[k] for k in ('id', 'robot_id', 'subject', 'status', 'attempts', 'created_at', 'error')} for r in store.all('notifications')[:100]]

    @app.post('/api/notifications/{id}/retry')
    def retry_notification(id: str, user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '仅管理员可重新发送邮件')
        with store.tx() as c:
            row = store.get('notifications', id, c)
            if not row or row['status'] not in ('FAILED', 'OUTCOME_UNKNOWN'):
                error(409, '这条邮件不需要人工重试')
            row.update(status='PENDING', attempts=0, next_attempt_at=stamp(), error='')
            store.put('notifications', id, row, c)
            store.audit('notification_retry', {'notification_id': id}, user['id'], c)
        return {'status': 'PENDING'}

    def planner():
        if platform.planner is None:
            from .planner import Planner
            platform.planner = Planner(platform)
        return platform.planner

    platform.agent_hub = AgentHub(platform, planner)

    @app.get('/api/conversations')
    def conversations(user=Depends(actor)):
        visible = {r['id'] for r in platform.visible_robots(user)}
        rows = [r for r in store.all('conversations') if r['user_id'] == user['id'] and set(r.get('robot_ids', [])) <= visible]
        return [{k: r[k] for k in ('id', 'title', 'updated_at') if k in r} for r in sorted(rows, key=lambda r: r['updated_at'], reverse=True)][:100]

    @app.get('/api/conversations/{id}')
    def conversation(id: str, user=Depends(actor)):
        row = platform.agent_hub.conversation(user, id)
        runs = [r for r in store.all('agent_runs') if r['conversation_id'] == id]
        for run in runs:
            if run['status'] not in ('COMPLETED', 'CANCELLED', 'NEEDS_CENTRAL_ACTION', 'FAILED', 'COMMAND_SUBMITTED'):
                platform.agent_hub.schedule(run['id'])
        return row | {'runs': [platform.agent_hub.public_run(r) for r in sorted(runs, key=lambda r: r['created_at'])]}

    @app.post('/api/agent-runs/{id}/cancel')
    def cancel_agent_run(id: str, user=Depends(actor)):
        return platform.agent_hub.cancel(user, id)

    @app.post('/agent/commands/{id}/claim')
    def claim_agent_command(id: str, device=Depends(robot)):
        return platform.agent_hub.claim(device, id)

    @app.post('/agent/commands/{id}/result')
    def agent_command_result(id: str, body: AgentToolResult, device=Depends(robot)):
        return platform.agent_hub.result(device, id, body)

    @app.post('/api/settings/test-model')
    def test_model(user=Depends(actor)):
        if user['role'] != 'admin':
            error(403, '需要管理员权限')
        if not platform.public_settings()['model_configured']:
            return {'ok': False, 'detail': '尚未配置批准的内网模型接口，请先保存基础地址与模型名称'}
        try:
            planner().gateway([{'role': 'user', 'content': 'Reply with OK.'}], structured=False)
            return {'ok': True, 'detail': '模型接口连接成功'}
        except Exception as exc:
            return {'ok': False, 'detail': str(exc)[:500]}

    @app.post('/agent/plan')
    def plan(body: PlanRequest, device=Depends(robot)):
        assignment = platform.assignment(device['id'], body.assignment_id, active=True)
        if assignment.get('plan_mode') == 'command':
            error(409, '单次中台命令使用签名设备命令通道，不生成周期 Trigger')
        return planner().plan(device['id'], body)

    @app.post('/api/chat')
    def chat(body: ChatRequest, user=Depends(actor)):
        body = body.model_copy(update={'message': redact_chat_credentials(body.message)})
        if body.agent_mode or body.target == 'all' or MENTION.search(body.message):
            return platform.agent_hub.submit(user, body)
        conversation_id = body.conversation_id or uid()
        if body.conversation_id:
            old = store.get('conversations', conversation_id)
            if not old or old['user_id'] != user['id'] or old['target'] != body.target:
                error(404, '会话不属于当前用户和对象')
        visible_device_ids = {r['id'] for r in platform.visible_robots(user)}
        reboot_command = parse_reboot_message(body.message)
        if reboot_command is not None:
            if body.target == 'leader':
                candidates = platform.visible_robots(user)
                if len(candidates) != 1:
                    error(400, '请先在对话中选择需要重启的具体员工，再下发重启指令')
                target_id = candidates[0]['id']
            else:
                platform.robot_for_actor(user, body.target)
                target_id = body.target
            card = create_reboot_card(platform, user, [target_id], body.message, reboot_command['force_apps_closed'], body.request_id, auto_login_once=reboot_command['auto_login_once'])
            operation = card['operations'][0]
            command = command_summary(operation)
            reply = '已保存并下发单次重启指令，执行与重新开机证据会同步到卡片。' + ('本次指令已明确授权强制关闭应用。' if operation['force_apps_closed'] else '本次指令使用非强制重启。')
            if operation.get('auto_login_once'):
                reply = '单次重启并进入桌面的请求已登记。请使用专用窗口配置本次登录，完成前不会重启电脑。'
            previous = store.get('conversations', conversation_id) or {'messages': []}
            store.put('conversations', conversation_id, {'id': conversation_id, 'user_id': user['id'], 'target': body.target, 'messages': (previous['messages'] + [{'role': 'user', 'content': body.message}, {'role': 'assistant', 'content': reply}])[-40:], 'updated_at': stamp()})
            return {'conversation_id': conversation_id, 'reply': reply, 'evidence': {'command': command}, 'model_used': False, 'command': command}
        evidence = {'robots': robots(user), 'tasks': [{'id': t['id'], 'title': t['title'], 'status': t['status']} for t in tasks(user)], 'triggers': [{'id': t['id'], 'name': t['definition']['name'], 'desired_state': t['desired_state'], 'reported_state': t['reported_state']} for t in triggers(user)], 'results': [r for r in store.all('results') if r['robot_id'] in visible_device_ids and (body.target == 'leader' or r['robot_id'] == body.target)][:20]}
        if body.target != 'leader':
            platform.robot_for_actor(user, body.target)
            evidence['robots'] = [r for r in evidence['robots'] if r['id'] == body.target]
            own_tasks = {a['task_id'] for a in store.all('assignments') if a['robot_id'] == body.target}
            evidence['tasks'] = [t for t in evidence['tasks'] if t['id'] in own_tasks]
            own_triggers = {t['id'] for t in store.all('triggers') if t['robot_id'] == body.target}
            evidence['triggers'] = [t for t in evidence['triggers'] if t['id'] in own_triggers]
        reply = '模型尚未配置。下方显示中台实际登记的设备、任务和 Trigger；配置批准的内网模型后可进行连续对话、规划与解释。'
        model_used = False
        previous = store.get('conversations', conversation_id) or {'messages': []}
        if platform.public_settings()['model_configured']:
            try:
                import json
                metadata = {k: v for k, v in evidence.items() if k != 'results'}
                messages = [{'role': 'system', 'content': '你是内网多 Agent 平台中台助手。只根据已验证证据解释；没有采集数据时明确说明。禁止宣称已执行重启、安装或任意操作。对话不会直接执行工具，任务通过任务卡片授权。原始文件／日志结果仅供用户查看，不默认发送模型。当前对象：' + body.target + '。真实元数据：' + json.dumps(metadata, ensure_ascii=False)[:16000]}] + previous['messages'][-10:] + [{'role': 'user', 'content': body.message}]
                reply = planner().gateway(messages, structured=False); model_used = True
            except Exception as exc:
                reply = '模型请求失败：' + str(exc)[:300]
        row = {'id': conversation_id, 'user_id': user['id'], 'target': body.target, 'messages': (previous['messages'] + [{'role': 'user', 'content': body.message}, {'role': 'assistant', 'content': reply}])[-40:], 'updated_at': stamp()}
        store.put('conversations', conversation_id, row)
        return {'conversation_id': conversation_id, 'reply': reply, 'evidence': evidence, 'model_used': model_used}

    @app.post('/api/robots/{id}/reboot')
    def reboot(id: str, body: RebootRequest, user=Depends(actor)):
        if user['role'] not in ('admin', 'approver'):
            error(403, '需要管理员或审批角色的明确授权')
        r = platform.robot_for_actor(user, id)
        if r['revoked']:
            error(409, '已撤销员工不能重启')
        reason = body.reason.strip()
        if not reason or len(reason) > 1000:
            error(400, '请填写重启原因')
        card = create_reboot_card(platform, user, [id], reason, body.force_apps_closed, body.request_id, auto_login_once=body.auto_login_once)
        return card['operations'][0]

    @app.get('/api/reboots')
    def reboot_operations(user=Depends(actor)):
        visible = {r['id'] for r in platform.visible_robots(user)}
        return [o for o in store.all('reboots') if o['robot_id'] in visible]

    @app.post('/api/reboots/{id}/login')
    def reboot_login(id: str, body: RebootLoginRequest, user=Depends(actor)):
        return configure_login(platform, user, id, body)

    @app.post('/api/reboots/{id}/confirm')
    def confirm_reboot(id: str, body: RebootConfirmation, user=Depends(actor)):
        if user['role'] not in ('admin', 'approver'):
            error(403, '需要管理员或审批角色的明确授权')
        with store.tx() as c:
            op = store.get('reboots', id, c)
            if not op:
                error(404, '重启操作不存在')
            device = platform.robot_for_actor(user, op['robot_id'], c)
            if device['revoked'] or not device.get('capabilities', {}).get('reboot_force_supported'):
                error(409, '设备已撤销或不支持强制重启')
            if op.get('confirmed_by') == user['id'] and op['status'] in ('PREPARING', 'SUBMITTED', 'VERIFYING_LOGIN', 'VERIFIED', 'OUTCOME_UNKNOWN') and op.get('force_apps_closed') is True:
                return op
            if op['status'] != 'AWAITING_CONFIRMATION' or dt(op['expires_at']) <= utcnow():
                error(409, '重启请求已结束或过期，请重新发起')
            op.update(status='PREPARING', authorized=True, force_apps_closed=True, confirmed_by=user['id'], confirmed_at=stamp(), execute_at=stamp(), expires_at=(utcnow() + timedelta(minutes=5)).isoformat(), authorization_ref='human:' + user['id'])
            store.put('reboots', id, op, c)
            sync_reboot_card(platform, op, c)
            store.audit('reboot_force_confirmed', {'operation_id': id, 'force_apps_closed': True}, user['id'], c, robot_id=device['id'], task_id=op.get('task_id'))
            return op

    @app.post('/agent/reboots/{id}/login-secret')
    def reboot_login_secret(id: str, request: Request, device=Depends(robot)):
        return claim_login_secret(platform, device, id, request.headers['authorization'][7:])

    @app.post('/api/reboots/{id}/cancel')
    def cancel_reboot(id: str, user=Depends(actor)):
        if user['role'] not in ('admin', 'approver'):
            error(403, '需要管理员或审批角色')
        with store.tx() as c:
            op = store.get('reboots', id, c)
            if not op:
                error(404, '重启操作不存在')
            platform.robot_for_actor(user, op['robot_id'], c)
            if op['status'] == 'CANCELLED':
                return op
            if op['status'] not in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING') or op.get('last_dispatched_at'):
                error(409, '指令已经下发或操作已结束，不能保证取消；请核验设备状态')
            op.update(status='CANCELLED', desired_state='CANCEL', cancelled_at=stamp(), cancelled_by=user['id'])
            store.delete('reboot_secrets', id, c)
            store.put('reboots', id, op, c)
            sync_reboot_card(platform, op, c)
            store.audit('reboot_cancelled', {'operation_id': id}, user['id'], c, robot_id=op['robot_id'], task_id=op.get('task_id'))
        return op

    @app.post('/agent/reboot-intent')
    def reboot_intent(body: dict, device=Depends(robot)):
        with store.tx() as c:
            a = platform.assignment(device['id'], body.get('assignment_id'), c, active=True)
            t = store.get('triggers', body.get('trigger_id', ''), c)
            if 'computer.reboot' not in a['allowed_tools'] or not t or t['assignment_id'] != a['id'] or t['desired_state'] != 'ENABLED' or not any(s['tool'] == 'computer.reboot' for s in t['definition']['script']['steps']):
                error(403, '整机重启未获当前任务和 Trigger 授权')
            if not body.get('occurrence_id'):
                error(400, '重启需要持久化触发标识')
            if not a.get('lease_until') or dt(a['lease_until']) <= utcnow():
                error(403, '执行租约已失效')
            op = platform.create_reboot(device['id'], str(body.get('reason', '任务预授权重启'))[:1000], t['authorization_ref'], body['occurrence_id'], c)
            return platform.secrets.sign({'robot_id': device['id'], 'issued_at': stamp(), 'expires_at': (utcnow() + timedelta(seconds=60)).isoformat(), 'commands': [op], 'assignments': [], 'triggers': []})

    static = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'
    if static.exists():
        app.mount('/', StaticFiles(directory=static, html=True), name='web')
    return app
