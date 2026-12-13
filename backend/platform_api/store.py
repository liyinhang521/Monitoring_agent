"""Transactional SQLite document store with immutable event IDs."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading
import uuid


def utcnow():
    return datetime.now(timezone.utc)


def stamp():
    return utcnow().isoformat()


def uid():
    return str(uuid.uuid4())


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        self.local = threading.local()
        with self.tx() as conn:
            conn.execute('CREATE TABLE IF NOT EXISTS records (kind TEXT NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind,id))')
            for field in ('robot_id', 'task_id', 'assignment_id', 'token_hash'):
                conn.execute(f"CREATE INDEX IF NOT EXISTS records_{field} ON records(kind,json_extract(body,'$.{field}'))")

    @contextmanager
    def tx(self):
        with self.lock:
            existing = getattr(self.local, 'connection', None)
            if existing is not None:
                yield existing
                return
            conn = sqlite3.connect(self.path, timeout=15)
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA synchronous=FULL')
            conn.execute('BEGIN IMMEDIATE')
            self.local.connection = conn
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                self.local.connection = None
                conn.close()

    def get(self, kind, id, conn=None):
        if conn is None:
            with self.tx() as c:
                return self.get(kind, id, c)
        row = conn.execute('SELECT body FROM records WHERE kind=? AND id=?', (kind, id)).fetchone()
        return json.loads(row[0]) if row else None

    def all(self, kind, conn=None):
        if conn is None:
            with self.tx() as c:
                return self.all(kind, c)
        limit = 1000 if kind in ('results', 'events') else 20000
        return [json.loads(r[0]) for r in conn.execute('SELECT body FROM records WHERE kind=? ORDER BY rowid DESC LIMIT ?', (kind, limit))]

    def find(self, kind, field, value, conn=None, limit=1000):
        if field not in ('robot_id', 'task_id', 'assignment_id', 'token_hash'):
            raise ValueError('Unsupported indexed field')
        if conn is None:
            with self.tx() as c:
                return self.find(kind, field, value, c, limit)
        return [json.loads(r[0]) for r in conn.execute(f"SELECT body FROM records WHERE kind=? AND json_extract(body,'$.{field}')=? ORDER BY rowid DESC LIMIT ?", (kind, value, limit))]

    def prune(self, result_cutoff, audit_cutoff, conn):
        conn.execute("DELETE FROM records WHERE kind='results' AND json_extract(body,'$.received_at') < ?", (result_cutoff,))
        conn.execute("""DELETE FROM records WHERE kind='events' AND json_extract(body,'$.created_at') <
                     CASE WHEN json_extract(body,'$.task_id') IS NOT NULL THEN ? ELSE ? END""", (result_cutoff, audit_cutoff))
        # Keep command identities for late/duplicate receipts, but expire evidence
        # in both copies. Do not disturb a running model/tool exchange.
        old = conn.execute("""SELECT c.id,c.body->>'run_id' FROM records c JOIN records r
            ON r.kind='agent_runs' AND r.id=c.body->>'run_id'
            WHERE c.kind='agent_commands' AND c.body->>'history_expired' IS NULL
            AND r.body->>'status' IN ('COMPLETED','FAILED','CANCELLED','NEEDS_CENTRAL_ACTION')
            AND r.body->>'expires_at' < ?
            AND COALESCE(c.body->>'completed_at',c.body->>'created_at',c.body->>'claimed_at',r.body->>'created_at') < ?""",
            (stamp(), result_cutoff)).fetchall()
        for id, run_id in old:
            command = self.get('agent_commands', id, conn)
            command['step'] = {'tool': command['step']['tool']}
            command.pop('result', None)
            command.pop('allowed_paths', None)
            command['history_expired'] = True
            self.put('agent_commands', id, command, conn)
            run = self.get('agent_runs', run_id, conn)
            for step in run.get('steps', []):
                if step.get('command_id') == id:
                    for key in ('parameters', 'feedback', 'data', 'error', 'reason'):
                        step.pop(key, None)
            self.put('agent_runs', run_id, run, conn)
        conn.execute("DELETE FROM records WHERE kind='sessions' AND json_extract(body,'$.expires_at') < ?", (stamp(),))

    def put(self, kind, id, body, conn=None):
        if conn is None:
            with self.tx() as c:
                return self.put(kind, id, body, c)
        conn.execute('INSERT INTO records(kind,id,body) VALUES (?,?,?) ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body', (kind, id, json.dumps(body, ensure_ascii=False, separators=(',', ':'), allow_nan=False)))

    def delete(self, kind, id, conn):
        conn.execute('DELETE FROM records WHERE kind=? AND id=?', (kind, id))

    def audit(self, type, data, actor=None, conn=None, **links):
        id = uid()
        row = {'id': id, 'type': type, 'data': data, 'actor': actor, 'created_at': stamp(), **links}
        self.put('events', id, row, conn)
        return row
