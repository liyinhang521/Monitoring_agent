import { useState } from 'react';
import { Pause, Play, Square, Trash2 } from 'lucide-react';
import { post } from './api';
import type { Task, User } from './types';
import { ActionButton, ErrorNotice, Modal } from './ui';

export function TaskActions({ task, user, refresh, reportError, onDeleted }: { task: Task; user: User; refresh: () => void; reportError: (message: string) => void; onDeleted: () => void }) {
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const canManage = user.role === 'admin' || ['owner', 'approver'].includes(user.role) && task.created_by === user.id;
  const stopped = task.status === 'STOPPED';
  const paused = task.status === 'PAUSED';
  if (!canManage) return null;

  async function control(action: 'pause' | 'start' | 'stop') {
    setBusy(true); reportError('');
    try { await post(`/tasks/${encodeURIComponent(task.id)}/control`, { action }); refresh(); }
    catch (e) { reportError(e instanceof Error ? e.message : '操作失败，请重试'); }
    finally { setBusy(false); }
  }
  async function remove() {
    setBusy(true); setDeleteError(''); reportError('');
    try { await post(`/tasks/${encodeURIComponent(task.id)}/delete`); setDeleting(false); onDeleted(); refresh(); }
    catch (e) { setDeleteError(e instanceof Error ? e.message : '删除失败，请重试'); }
    finally { setBusy(false); }
  }

  return <>
    {task.plan_mode !== 'command' && (stopped || paused) && <ActionButton className="button small" aria-label={`启动 ${task.title}`} busy={busy} onClick={() => void control('start')}><Play size={14} />启动</ActionButton>}
    {task.plan_mode !== 'command' && !stopped && !paused && <ActionButton className="icon-button" aria-label={`暂停 ${task.title}`} busy={busy} onClick={() => void control('pause')}><Pause size={15} /></ActionButton>}
    {!stopped && <ActionButton className="button small" aria-label={`停止 ${task.title}`} busy={busy} onClick={() => void control('stop')}><Square size={14} />停止</ActionButton>}
    <button className="button small danger-button" aria-label={`删除 ${task.title}`} disabled={busy} onClick={() => { setDeleteError(''); setDeleting(true); }}><Trash2 size={14} />删除</button>
    {deleting && <Modal title="删除任务" onClose={() => { if (!busy) setDeleting(false); }}>
      <div className="form-stack">
        <p>删除“{task.title}”后，任务会停止并从列表移除，执行历史和操作证据保留。</p>
        <p className="muted">离线机器人将在下次连接或租约到期后停止新增执行。已经下发的单次重启指令需要先确认是否能够取消。</p>
        <ErrorNotice message={deleteError} />
        <div className="modal-actions"><button className="button" disabled={busy} onClick={() => setDeleting(false)}>取消</button><ActionButton className="button danger-button" busy={busy} onClick={() => void remove()}>确认删除</ActionButton></div>
      </div>
    </Modal>}
  </>;
}
