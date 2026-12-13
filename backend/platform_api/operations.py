"""Persistent incident reporting, unattended checks and bounded mail delivery."""
from datetime import datetime, timedelta
from email.message import EmailMessage
import hashlib
import smtplib
import ssl
import threading

from .store import stamp, utcnow


MAIL_DEFAULTS = {
    'mail_enabled': False, 'smtp_host': '', 'smtp_port': 587,
    'smtp_security': 'starttls', 'smtp_username': '', 'mail_from': '',
    'mail_recipients': [], 'heartbeat_timeout_seconds': 90,
    'task_timeout_seconds': 180,
}


def date(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo else None
    except (TypeError, ValueError):
        return None


class Operations:
    def __init__(self, platform):
        self.p = platform
        self.store = platform.store
        self.stop_event = threading.Event()
        self.thread = None
        self.last_prune = None

    def start(self):
        self.stop_event.clear()
        with self.store.tx() as c:
            for row in self.store.all('notifications', c):
                if row['status'] == 'SENDING':
                    row.update(status='OUTCOME_UNKNOWN', error='发送进程中断，需人工确认后重试')
                    self.store.put('notifications', row['id'], row, c)
        self.thread = threading.Thread(target=self.run, name='platform-monitor', daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=12)

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.sweep()
                self.deliver_one()
            except Exception as exc:
                # Record the class, never SMTP credentials or raw server responses.
                self.store.audit('platform_monitor_error', {'error': type(exc).__name__})
            self.stop_event.wait(5)

    def open_alert(self, id, robot_id, title, reason, conn, *, kind='execution',
                   task_id=None, assignment_id=None, trigger_id=None, run_id=None,
                   owner_id=None, revision=None, control_seq=None, touch=True):
        old = self.store.get('alerts', id, conn)
        fresh = not old or old.get('status') in ('RESOLVED', 'CLOSED')
        if old and not fresh and not touch:
            return old
        row = old or {'id': id, 'created_at': stamp(), 'count': 0, 'cycle': 0}
        if fresh:
            row.update(cycle=row.get('cycle', 0) + 1, acknowledged=False, opened_at=stamp())
            for key in ('acknowledged_at', 'acknowledged_by', 'recovered_at', 'recovery_reason'):
                row.pop(key, None)
        row.update(robot_id=robot_id, task_id=task_id, assignment_id=assignment_id,
                   trigger_id=trigger_id, run_id=run_id, owner_id=owner_id,
                   type=kind, title=title, reason=str(reason)[:2000],
                   status='OPEN', last_seen=stamp(), count=row['count'] + 1,
                   revision=revision, control_seq=control_seq)
        self.store.put('alerts', id, row, conn)
        if fresh:
            self.notify(row, 'opened', conn)
            self.report(row, f"发现异常：{title}。{row['reason']}", 'opened', conn)
        return row

    def resolve(self, id, reason, conn, *, status='RESOLVED'):
        row = self.store.get('alerts', id, conn)
        if not row or row.get('status') in ('RESOLVED', 'CLOSED'):
            return
        if row.get('status') == 'ACKNOWLEDGED':
            row['acknowledged'] = True
        row.update(status=status, recovered_at=stamp(), recovery_reason=str(reason)[:2000])
        self.store.put('alerts', id, row, conn)
        phase = 'recovered' if status == 'RESOLVED' else 'closed'
        if status == 'RESOLVED':
            self.notify(row, phase, conn)
        self.report(row, ('已恢复：' if status == 'RESOLVED' else '检查结束：') + str(reason), phase, conn)

    def report(self, alert, content, phase, conn):
        task = self.store.get('tasks', alert.get('task_id'), conn) if alert.get('task_id') else None
        run_ids = {alert.get('run_id'), (task or {}).get('origin_run_id')} - {None}
        conversations = set()
        for id in run_ids:
            run = self.store.get('agent_runs', id, conn)
            if run:
                conversations.add(run['conversation_id'])
        robot = self.store.get('robots', alert.get('robot_id'), conn) if alert.get('robot_id') else None
        name = (robot or {}).get('hostname', '中台')
        report_id = f"{alert['id']}:{alert.get('cycle', 1)}:{phase}"
        for id in conversations:
            row = self.store.get('conversations', id, conn)
            if row and not any(m.get('report_id') == report_id for m in row['messages']):
                row['messages'].append({'id': report_id, 'report_id': report_id,
                                        'role': 'assistant', 'robot_name': name,
                                        'content': content, 'time': stamp()})
                row['messages'] = row['messages'][-100:]
                row['updated_at'] = stamp()
                self.store.put('conversations', id, row, conn)

    def notify(self, alert, phase, conn):
        settings = MAIL_DEFAULTS | self.p.settings(conn)
        if not settings['mail_enabled']:
            return
        id = f"{alert['id']}:{alert.get('cycle', 1)}:{phase}"
        if self.store.get('notifications', id, conn):
            return
        robot = self.store.get('robots', alert.get('robot_id'), conn) if alert.get('robot_id') else None
        name = (robot or {}).get('hostname', '中台')
        label = '异常提醒' if phase == 'opened' else '恢复结果'
        body = f"机器人：{name}\n任务：{alert.get('task_id') or '设备监控'}\n异常：{alert['title']}\n原因：{alert['reason']}\n"
        if phase == 'recovered':
            body += f"处理结果：{alert.get('recovery_reason', '')}\n恢复时间：{alert.get('recovered_at', '')}\n"
        self.store.put('notifications', id, {
            'id': id, 'alert_id': alert['id'], 'robot_id': alert.get('robot_id'),
            'phase': phase, 'subject': f"[协作中台] {label} · {name} · {alert['title']}",
            'body': body, 'sender': settings['mail_from'],
            'recipients': settings['mail_recipients'], 'pending_recipients': settings['mail_recipients'],
            'status': 'PENDING', 'attempts': 0, 'created_at': stamp(),
            'next_attempt_at': stamp(), 'error': '',
        }, conn)

    def event(self, robot, assignment, trigger, request, conn):
        data = request.data
        if not assignment:
            if request.type == 'trigger_error':
                self.open_alert(robot['id'] + ':execution', robot['id'], '机器人执行异常',
                                data.get('reason', '执行异常'), conn)
            return
        links = {'task_id': assignment['task_id'], 'assignment_id': assignment['id']}
        failure_key = 'assignment:' + assignment['id'] + ':failure'
        if request.type == 'task_state' and data.get('control_seq') == assignment['control_seq'] and assignment['desired_state'] == 'RUNNING':
            status = data.get('status')
            existing = [row for row in self.store.find('alerts', 'assignment_id', assignment['id'], conn)
                        if row.get('type') in ('execution', 'task_failure') and row['status'] not in ('RESOLVED', 'CLOSED')]
            if status in ('ERROR', 'FAILED', 'REPAIRING', 'NEEDS_CENTRAL_ACTION') or status == 'PREPARING' and existing:
                rows = existing or [self.open_alert(failure_key, robot['id'], '监控任务需要处理', data.get('reason', status), conn, kind='task_failure', **links)]
                for row in rows:
                    row['status'] = 'REPAIRING' if status == 'PREPARING' else status if status != 'ERROR' else 'OPEN'
                    row['processing_reason'] = str(data.get('reason', status))[:2000]
                    self.store.put('alerts', row['id'], row, conn)
                    if row['status'] == 'REPAIRING':
                        self.report(row, '正在自动修正监控脚本，修正后将验证运行结果。', 'repairing', conn)
                    elif row['status'] in ('FAILED', 'NEEDS_CENTRAL_ACTION'):
                        self.report(row, '自动处理未完成，需要中台处理：' + row['processing_reason'], 'failed', conn)
        if not trigger:
            return
        links.update(trigger_id=trigger['id'], revision=trigger['revision'], control_seq=trigger['control_seq'])
        active = assignment['desired_state'] == 'RUNNING' and trigger['desired_state'] == 'ENABLED'
        versioned = data.get('revision') == trigger['revision'] and data.get('control_seq') == trigger['control_seq']
        compatible = (data.get('revision') is None or data.get('revision') == trigger['revision']) and (data.get('control_seq') is None or data.get('control_seq') == trigger['control_seq'])
        execution_key = trigger['id'] + ':execution'
        failure = self.store.get('alerts', failure_key, conn)
        if failure and failure['status'] not in ('RESOLVED', 'CLOSED') and failure.get('trigger_id') in (None, trigger['id']):
            execution_key = failure_key
        if request.type == 'trigger_error' or (request.type == 'execution_result' and data.get('outcome') != 'success'):
            if active and compatible:
                self.open_alert(execution_key, robot['id'], '监控执行异常', data.get('error') or data.get('reason') or '执行异常', conn, **links)
        if request.type == 'execution_result':
            if active and compatible:
                self.store.put('assignment_health', assignment['id'], {'id': assignment['id'], 'last_result_at': stamp()}, conn)
            if active and versioned and data.get('outcome') == 'success' and data.get('execution_phase', 'normal') == 'normal':
                self.resolve(execution_key, '监控任务已重新成功执行', conn)
                self.resolve(failure_key, '监控任务已重新成功执行', conn)
                for dependent in self.store.all('triggers', conn):
                    definition = dependent['definition']
                    if definition['type'] == 'task_result' and definition['source_assignment_id'] == assignment['id'] and dependent['desired_state'] == 'ENABLED':
                        target = self.store.get('assignments', dependent['assignment_id'], conn)
                        if target and target['desired_state'] == 'RUNNING':
                            self.resolve(dependent['id'] + ':dependency', '关联来源任务已成功执行', conn)
                for result in data.get('tool_results', []):
                    if result.get('tool') == 'service.status':
                        service = result.get('data', {})
                        if str(service.get('status', '')).lower() == 'running' and service.get('service_name') == trigger['definition'].get('service_name'):
                            self.resolve(trigger['id'] + ':service', '服务已恢复运行：' + service['service_name'], conn)
        if request.type == 'repair_completed' and active and versioned:
            incidents = [self.store.get('alerts', id, conn) for id in {execution_key, failure_key}]
            opened = max((row.get('opened_at', row['created_at']) for row in incidents if row and row['status'] not in ('RESOLVED', 'CLOSED')), default=stamp())
            evidence = [r['data'] for r in self.store.find('results', 'assignment_id', assignment['id'], conn)
                        if r['trigger_id'] == trigger['id'] and r['data'].get('revision') == trigger['revision']
                        and r['data'].get('control_seq') == trigger['control_seq']
                        and r.get('received_at', '') >= opened
                        and r['data'].get('execution_phase') == 'repair_observation'][:3]
            starts = [date(r.get('started_at')) for r in evidence]
            finishes = [date(r.get('finished_at')) for r in evidence]
            valid = all(r.get('outcome') == 'success' and r.get('tool_results') and all(tool.get('tool') not in ('file.write', 'command.run', 'service.control', 'desktop.launch', 'computer.reboot') for tool in r['tool_results']) for r in evidence)
            if len(evidence) >= 3 and valid and all(starts) and all(finishes) and all(start <= finish <= utcnow() + timedelta(seconds=5) for start, finish in zip(starts, finishes)) and (max(finishes) - min(starts)).total_seconds() >= 30:
                reason = '监控脚本已自动修正，连续三次有效执行并观察至少 30 秒，验证恢复'
                self.resolve(execution_key, reason, conn)
                self.resolve(failure_key, reason, conn)
        if request.type not in ('trigger_fired', 'trigger_recovered') or not active or not versioned or data.get('execution_phase', 'normal') != 'normal':
            return
        at = date(data.get('fired_at') if request.type == 'trigger_fired' else data.get('collected_at'))
        if not at or not 0 <= (utcnow() - at).total_seconds() < 60:
            return
        definition = trigger['definition']
        if definition['type'] == 'condition':
            key = trigger['id'] + ':threshold'
            old = self.store.get('alerts', key, conn)
            if old and (date(old.get('last_seen')) or at) > at:
                return
            if request.type == 'trigger_fired':
                row = self.open_alert(key, robot['id'], 'CPU 条件告警', f"CPU 达到授权条件：{definition['threshold']}%，持续 {definition['duration_seconds']} 秒", conn, kind='cpu_threshold', **links)
                row['last_seen'] = at.isoformat()
                self.store.put('alerts', key, row, conn)
            else:
                value = data.get('value')
                if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= definition['recovery_threshold']:
                    self.resolve(key, f'CPU 已恢复至 {value}%', conn)
        elif definition['type'] == 'service_state' and definition['target_status'] == 'stopped':
            if request.type == 'trigger_fired':
                self.open_alert(trigger['id'] + ':service', robot['id'], '业务服务停止', '监控发现服务停止：' + definition['service_name'], conn, kind='service_stopped', **links)
            elif data.get('service_name') == definition['service_name'] and str(data.get('status', '')).lower() == 'running':
                self.resolve(trigger['id'] + ':service', '监控确认服务已恢复运行：' + definition['service_name'], conn)
        elif request.type == 'trigger_fired' and definition['type'] == 'task_result' and definition['outcome'] == 'error':
            self.open_alert(trigger['id'] + ':dependency', robot['id'], '来源任务执行失败', '监控发现关联来源任务执行失败', conn, kind='dependency_failed', **links)

    def monitor_links(self, alert, conn):
        """Recover legacy task links while keeping each device's scope separate."""
        robot_id = alert.get('robot_id')
        trigger = self.store.get('triggers', alert.get('trigger_id'), conn) if alert.get('trigger_id') else None
        if trigger and trigger.get('robot_id') != robot_id:
            trigger = None
        assignment_id = alert.get('assignment_id') or (trigger or {}).get('assignment_id')
        assignment = self.store.get('assignments', assignment_id, conn) if assignment_id else None
        if assignment and (assignment.get('robot_id') != robot_id or trigger and trigger.get('assignment_id') != assignment['id']):
            assignment = None
            trigger = None
        task_id = alert.get('task_id') or (assignment or {}).get('task_id') or (trigger or {}).get('task_id')
        task = self.store.get('tasks', task_id, conn) if task_id else None
        if task and (robot_id not in task.get('robot_ids', []) or any(row and row.get('task_id') != task['id'] for row in (assignment, trigger))):
            return None, None, None
        return task, assignment, trigger

    def close_inactive_alerts(self, conn):
        for alert in self.store.all('alerts', conn):
            if alert.get('status') in ('RESOLVED', 'CLOSED'):
                continue
            if alert.get('type') == 'login_cleanup':
                continue
            task, assignment, trigger = self.monitor_links(alert, conn)
            if (task and task.get('status') in ('PAUSED', 'STOPPED')) or (assignment and assignment.get('desired_state') in ('PAUSED', 'STOPPED')):
                self.resolve(alert['id'], '监控任务已暂停或停止，检查结束', conn, status='CLOSED')
            elif trigger and trigger.get('desired_state') in ('PAUSED', 'DISABLED'):
                self.resolve(alert['id'], '监控规则已暂停或停用，检查结束', conn, status='CLOSED')

    def sweep(self, now=None):
        now = now or utcnow()
        with self.store.tx() as c:
            settings = MAIL_DEFAULTS | self.p.settings(c)
            from .reboot_commands import sync_reboot_card
            for op in self.store.all('reboots', c):
                if op['status'] in ('AWAITING_CONFIRMATION', 'AWAITING_CONFIGURATION', 'PREPARING') and date(op['expires_at']) <= now:
                    op['status'] = 'EXPIRED'
                    self.store.delete('reboot_secrets', op['operation_id'], c)
                    self.store.put('reboots', op['operation_id'], op, c)
                    sync_reboot_card(self.p, op, c)
                cleanup_key = 'reboot:' + op['operation_id'] + ':login-cleanup'
                if op.get('login_cleanup') == 'FAILED':
                    self.open_alert(cleanup_key, op['robot_id'], '临时登录配置清理失败', op.get('error') or '机器人正在重试清理，请查看本次重启执行记录', c, kind='login_cleanup', task_id=op.get('task_id'), touch=False)
                elif op.get('login_cleanup') == 'CLEARED':
                    self.resolve(cleanup_key, '机器人已确认临时登录配置清理完成', c)
            robots = {r['id']: r for r in self.store.all('robots', c)}
            for robot in robots.values():
                key = 'robot:' + robot['id'] + ':offline'
                if robot['revoked']:
                    self.resolve(key, '机器人已撤销，不再检查连接', c, status='CLOSED')
                    continue
                seen = date(robot.get('last_seen'))
                if not seen or (now - seen).total_seconds() >= settings['heartbeat_timeout_seconds']:
                    self.open_alert(key, robot['id'], '机器人连接中断', '超过心跳期限未收到机器人报告', c, kind='robot_offline', touch=False)
                else:
                    self.resolve(key, '机器人已重新连接并恢复心跳', c)
            for a in self.store.all('assignments', c):
                key = 'assignment:' + a['id'] + ':stalled'
                robot = robots.get(a['robot_id'])
                if not robot or robot['revoked'] or a['desired_state'] != 'RUNNING':
                    self.resolve(key, '任务已暂停、停止或机器人已撤销', c, status='CLOSED')
                    continue
                if a.get('plan_mode') == 'command':
                    continue
                seen = date(robot.get('last_seen'))
                if not seen or (now - seen).total_seconds() >= settings['heartbeat_timeout_seconds']:
                    continue
                triggers = self.store.find('triggers', 'assignment_id', a['id'], c)
                if triggers and not any(t['desired_state'] == 'ENABLED' for t in triggers):
                    self.resolve(key, '监控规则已暂停或停用', c, status='CLOSED')
                    continue
                intervals = [t['definition']['interval_seconds'] for t in triggers if t['definition']['type'] == 'interval' and t['desired_state'] == 'ENABLED']
                tick = date(robot.get('capabilities', {}).get('scheduler_last_tick_at'))
                health = self.store.get('assignment_health', a['id'], c) or {}
                baseline = date(health.get('last_result_at') or a.get('created_at')) or now
                grace = max(settings['task_timeout_seconds'], max(intervals, default=0) * 2)
                stalled = (tick is not None and (now - tick).total_seconds() > settings['task_timeout_seconds']) or ((intervals or not triggers) and (now - baseline).total_seconds() > grace)
                if stalled:
                    self.open_alert(key, robot['id'], '监控任务没有按时产出结果', '机器人在线，但监控调度或执行结果已超时', c,
                                    kind='task_stalled', task_id=a['task_id'], assignment_id=a['id'], touch=False)
                else:
                    self.resolve(key, '监控调度和执行结果已恢复', c)
            self.close_inactive_alerts(c)
            if self.last_prune is None or now - self.last_prune >= timedelta(hours=1):
                self.store.prune((now - timedelta(days=settings['data_retention_days'])).isoformat(),
                                 (now - timedelta(days=180)).isoformat(), c)
                self.last_prune = now
        if self.p.agent_hub:
            # Progress is independent of whether a user has the chat open.
            self.p.agent_hub.pump()

    def deliver_one(self, now=None):
        now = now or utcnow()
        with self.store.tx() as c:
            settings = MAIL_DEFAULTS | self.p.settings(c)
            if not settings['mail_enabled']:
                return False
            row = next((r for r in reversed(self.store.all('notifications', c))
                        if r['status'] in ('PENDING', 'RETRY') and (date(r['next_attempt_at']) or now) <= now), None)
            if not row:
                return False
            row.update(status='SENDING', attempts=row['attempts'] + 1)
            self.store.put('notifications', row['id'], row, c)
        try:
            message = EmailMessage()
            message['From'] = row['sender']
            message['To'] = ', '.join(row['pending_recipients'])
            message['Subject'] = row['subject']
            message['Message-ID'] = '<' + hashlib.sha256(row['id'].encode()).hexdigest() + '@agent-operations>'
            message.set_content(row['body'])
            factory = smtplib.SMTP_SSL if settings['smtp_security'] == 'ssl' else smtplib.SMTP
            options = {'timeout': 10}
            if settings['smtp_security'] == 'ssl':
                options['context'] = ssl.create_default_context()
            with factory(settings['smtp_host'], settings['smtp_port'], **options) as smtp:
                if settings['smtp_security'] == 'starttls':
                    smtp.starttls(context=ssl.create_default_context())
                if settings['smtp_username']:
                    smtp.login(settings['smtp_username'], self.p.secrets.decrypt(settings['smtp_password_encrypted']) if settings.get('smtp_password_encrypted') else '')
                refused = smtp.send_message(message, from_addr=row['sender'], to_addrs=row['pending_recipients'])
                if refused:
                    row['pending_recipients'] = list(refused)
                    raise smtplib.SMTPRecipientsRefused(refused)
            row.update(status='SENT', sent_at=stamp(), error='', pending_recipients=[])
        except Exception as exc:
            row.update(status='FAILED' if row['attempts'] >= 3 else 'RETRY',
                       error=type(exc).__name__, next_attempt_at=(now + timedelta(seconds=60 * 2 ** (row['attempts'] - 1))).isoformat())
        with self.store.tx() as c:
            self.store.put('notifications', row['id'], row, c)
        return True
