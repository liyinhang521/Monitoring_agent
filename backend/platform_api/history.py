"""User-facing execution history. Apply visibility before pagination or detail lookup."""
from datetime import timedelta
import json

from .platform import error
from .store import utcnow


def read_history(platform, user, *, before=None, limit=30, task_id=None, robot_id=None,
                 occurrence_id=None, record_id=None, conn):
    store = platform.store
    if task_id:
        platform.task_for_actor(user, task_id, conn)
    if robot_id:
        platform.robot_for_actor(user, robot_id, conn)
    days = platform.settings(conn)['data_retention_days']
    params = dict(admin=user['role'] == 'admin', groups=json.dumps(user.get('groups', [])),
                  user=user['id'], cutoff=(utcnow() - timedelta(days=days)).isoformat(),
                  limit=limit + 1)
    # Execution results are also written to the event ledger. Show one receipt.
    clauses = ["""(
        (h.kind IN ('results','events') AND t.id IS NOT NULL
         AND (h.kind='results' OR h.body->>'type' != 'execution_result')
         AND (:admin OR NOT EXISTS (
           SELECT 1 FROM json_each(t.body,'$.robot_ids') targets
           LEFT JOIN records device ON device.kind='robots' AND device.id=targets.value
           WHERE device.id IS NULL OR device.body->>'group_name' NOT IN (SELECT value FROM json_each(:groups)))))
        OR (h.kind='agent_commands' AND h.body->>'history_expired' IS NULL AND run.body->>'user_id'=:user
            AND r.id IS NOT NULL AND (:admin OR r.body->>'group_name' IN (SELECT value FROM json_each(:groups)))
            AND NOT EXISTS (
              SELECT 1 FROM json_each(conv.body,'$.robot_ids') targets
              LEFT JOIN records device ON device.kind='robots' AND device.id=targets.value
              WHERE NOT :admin AND (device.id IS NULL OR device.body->>'group_name' NOT IN (SELECT value FROM json_each(:groups)))))
       )""", "COALESCE(h.body->>'received_at', h.body->>'completed_at', h.body->>'created_at', h.body->>'claimed_at', run.body->>'created_at') >= :cutoff"]
    if task_id:
        clauses.append("t.id=:task_id")
        params['task_id'] = task_id
    if robot_id:
        clauses.append("(r.id=:robot_id OR (h.body->>'robot_id' IS NULL AND :robot_id IN (SELECT value FROM json_each(t.body,'$.robot_ids'))))")
        params['robot_id'] = robot_id
    if occurrence_id:
        clauses.append("h.body->>'occurrence_id'=:occurrence")
        params['occurrence'] = occurrence_id
    if before is not None:
        clauses.append("h.rowid < :before")
        params['before'] = before
    if record_id:
        kind, _, id = record_id.partition(':')
        clauses.append("h.kind=:kind AND h.id=:id")
        params.update(kind=kind, id=id)
    sql = """SELECT h.rowid,h.kind,h.id,h.body,t.body->>'title',t.body->>'archived',
                    r.body->>'name',run.body->>'prompt',run.body->>'created_at',run.body->>'status'
             FROM records h
             LEFT JOIN records t ON t.kind='tasks' AND t.id=h.body->>'task_id'
             LEFT JOIN records r ON r.kind='robots' AND r.id=h.body->>'robot_id'
             LEFT JOIN records run ON h.kind='agent_commands' AND run.kind='agent_runs' AND run.id=h.body->>'run_id'
             LEFT JOIN records conv ON conv.kind='conversations' AND conv.id=run.body->>'conversation_id'
             WHERE h.kind IN ('events','results','agent_commands') AND """ + ' AND '.join(clauses) + " ORDER BY h.rowid DESC LIMIT :limit"
    rows = conn.execute(sql, params).fetchall()
    items = []
    for _, kind, id, raw, title, archived, machine, prompt, run_start, run_status in rows[:limit]:
        row = json.loads(raw)
        data = row.get('data') or {}
        is_chat = kind == 'agent_commands'
        ended = run_status in ('NEEDS_CENTRAL_ACTION', 'CANCELLED', 'FAILED', 'COMPLETED')
        status = data.get('outcome') or data.get('status') or data.get('action')
        if is_chat:
            status = row.get('result', {}).get('outcome') or row['status']
            if ended and status in ('PENDING', 'CLAIMED'):
                status = 'outcome_unknown' if status == 'CLAIMED' else 'not_executed'
        item = dict(key=f'{kind}:{id}', type='chat_tool' if is_chat else row['type'],
                    title=title or prompt, archived=bool(archived), robot=machine,
                    time=row.get('received_at') or row.get('completed_at') or row.get('created_at') or row.get('claimed_at') or run_start,
                    status=status, task_id=row.get('task_id'), occurrence_id=row.get('occurrence_id'))
        if record_id:
            if is_chat:
                detail = {k: row[k] for k in ('id', 'run_id', 'robot_id', 'created_at', 'claimed_at', 'completed_at') if k in row}
                detail['tool'] = row['step']['tool']
                # Do not publish tool arguments, file contents or command output as chat logs.
                detail.update(outcome=status, failure_stage=row.get('result', {}).get('failure_stage'))
            else:
                detail = {k: row[k] for k in ('id', 'task_id', 'robot_id', 'assignment_id', 'trigger_id', 'occurrence_id', 'event_id', 'created_at', 'received_at', 'data') if row.get(k) is not None}
            item['detail'] = detail
        items.append(item)
    if record_id:
        if not items:
            error(404, '记录已过保留期或无权查看')
        return items[0]
    return {'items': items, 'next_cursor': rows[limit - 1][0] if len(rows) > limit else None, 'retention_days': days}
