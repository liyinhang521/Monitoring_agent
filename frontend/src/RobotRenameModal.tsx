import { useState, type FormEvent } from 'react';
import { put } from './api';
import type { Robot } from './types';
import { ActionButton, ErrorNotice, Field, Modal } from './ui';

export function RobotRenameModal({ robot, onClose, onDone }: { robot: Robot; onClose: () => void; onDone: () => void }) {
  const [name, setName] = useState(robot.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const valid = !!name.trim() && name.length <= 128 && !/[\x00-\x1f\x7f]/.test(name);

  async function save(e: FormEvent) {
    e.preventDefault();
    if (!valid || busy || name.trim() === robot.name) return;
    setBusy(true); setError('');
    try { await put<Robot>(`/robots/${encodeURIComponent(robot.id)}/name`, { name: name.trim() }); onDone(); onClose(); }
    catch (e) { setError(e instanceof Error ? e.message : '重命名失败，请重试'); }
    finally { setBusy(false); }
  }

  return <Modal title="重命名机器人" onClose={onClose}>
    <form className="form-stack" onSubmit={save}>
      <p className="muted">主机：{robot.hostname} · 聊天标识：@{robot.profile?.alias ?? robot.hostname}</p>
      <Field label="机器人名称" hint="1–128 个字符，支持中文；首尾空格会自动去除。">
        <input required maxLength={128} value={name} disabled={busy} onChange={e => { setName(e.target.value); setError(''); }} />
        {!name.trim() && <span className="field-error">请输入机器人名称。</span>}
      </Field>
      <ErrorNotice message={error} />
      <div className="modal-actions">
        <button type="button" className="button" disabled={busy} onClick={onClose}>取消</button>
        <ActionButton type="submit" className="button primary" busy={busy} disabled={!valid || name.trim() === robot.name}>保存名称</ActionButton>
      </div>
    </form>
  </Modal>;
}
