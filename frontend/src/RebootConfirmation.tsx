import { useState, type FormEvent } from 'react';
import { post } from './api';
import { ActionButton, ErrorNotice, Modal } from './ui';

export function RebootConfirmation({ command, hostname, onClose, refresh }: { command: { operation_id: string }; hostname: string; onClose: () => void; refresh: () => void }) {
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!confirmed || busy) return;
    setBusy(true); setError('');
    try { await post(`/reboots/${command.operation_id}/confirm`, { force_apps_closed: true }); refresh(); onClose(); }
    catch (e) { setError(e instanceof Error ? e.message : '确认失败，请重试。'); }
    finally { setBusy(false); }
  }
  return <Modal title={`确认重启 · ${hostname}`} onClose={() => { if (!busy) onClose(); }}><form onSubmit={submit} className="reboot-login-form">
    <p>请先保存这台电脑上的工作。执行后会强制关闭正在运行的应用，未保存内容可能丢失。</p>
    <p>确认只适用于本次重启请求，机器人执行一次并上报结果。</p>
    <label className="reboot-force-option"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} disabled={busy} />我确认强制关闭应用并重启，已保存工作</label>
    <ErrorNotice message={error} />
    <div className="inline-actions"><button type="button" className="button" onClick={onClose} disabled={busy}>返回</button><ActionButton type="submit" className="button primary" disabled={!confirmed} busy={busy}>确认并重启</ActionButton></div>
  </form></Modal>;
}

export function PendingRebootActions({ operationId, status, hostname, canControl, refresh }: { operationId: string; status: string; hostname: string; canControl: boolean; refresh: () => void }) {
  const [open, setOpen] = useState(false); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  if (!canControl || status !== 'AWAITING_CONFIRMATION') return null;
  return <><div className="inline-actions"><button className="text-button" onClick={() => setOpen(true)}>确认强制重启</button><ActionButton className="text-button" busy={busy} onClick={async () => { setBusy(true); setError(''); try { await post(`/reboots/${operationId}/cancel`); refresh(); } catch (e) { setError(e instanceof Error ? e.message : '取消失败'); } finally { setBusy(false); } }}>取消本次重启</ActionButton></div><ErrorNotice message={error} />{open && <RebootConfirmation command={{ operation_id: operationId }} hostname={hostname} onClose={() => setOpen(false)} refresh={refresh} />}</>;
}
