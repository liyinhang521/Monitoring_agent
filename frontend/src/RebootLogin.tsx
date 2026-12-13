import { useRef, useState, type FormEvent } from 'react';
import { post } from './api';
import type { ChatReply } from './types';
import { ActionButton, ErrorNotice, Field, Modal } from './ui';

export function RebootLogin({ command, hostname, onClose, refresh }: { command: NonNullable<ChatReply['command']>; hostname: string; onClose: () => void; refresh: () => void }) {
  const [username, setUsername] = useState(''); const [domain, setDomain] = useState('.');
  const password = useRef<HTMLInputElement>(null);
  const [force, setForce] = useState(command.force_apps_closed);
  const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  function close() { if (password.current) password.current.value = ''; onClose(); }
  async function submit(event: FormEvent) {
    event.preventDefault(); if (busy || command.auto_login_reason) return;
    const secret = password.current?.value ?? '';
    if (!username.trim() || !secret) { setError('请填写 Windows 账号和登录密码。'); return; }
    setBusy(true); setError(''); if (password.current) password.current.value = '';
    try {
      await post(`/reboots/${command.operation_id}/login`, { username: username.trim(), domain: domain.trim(), password: secret, force_apps_closed: force });
      refresh(); close();
    } catch (e) { setError(e instanceof Error ? e.message : '本次登录配置失败，请检查电脑状态。'); }
    finally { setBusy(false); }
  }
  return <Modal title={`仅本次自动登录 · ${hostname}`} onClose={close}><form onSubmit={submit} autoComplete="off" className="reboot-login-form">
    <p>只为这条指令设置下一次登录。机器人检测到目标桌面后会清理临时登录配置；失败或超时也会清理并上报。</p>
    <p>点击执行后将重启这台电脑，请先保存工作。密码仅用于本次 Windows 登录，不会发送给聊天模型。</p>
    <ErrorNotice message={command.auto_login_reason ?? ''} />
    <Field label="Windows 账号" hint="本地账号、域账号或完整登录账号；不能用 Windows Hello PIN 代替密码。"><input value={username} onChange={e => setUsername(e.target.value)} maxLength={256} autoComplete="off" required disabled={busy || !!command.auto_login_reason} /></Field>
    <Field label="域或机器名" hint="本机账号填写 .，域账号填写所属域。"><input value={domain} onChange={e => setDomain(e.target.value)} maxLength={256} autoComplete="off" disabled={busy || !!command.auto_login_reason} /></Field>
    <Field label="Windows 登录密码"><input ref={password} type="password" autoComplete="off" maxLength={1024} required disabled={busy || !!command.auto_login_reason} /></Field>
    <label className="reboot-force-option"><input type="checkbox" checked={force} onChange={e => setForce(e.target.checked)} disabled={busy || command.force_apps_closed || !!command.auto_login_reason} />强制关闭正在运行的应用（未保存内容可能丢失）</label>
    <ErrorNotice message={error} />
    <div className="inline-actions"><button className="button" type="button" onClick={close} disabled={busy}>取消</button><ActionButton className="button primary" type="submit" busy={busy} disabled={!!command.auto_login_reason}>配置并执行本次重启</ActionButton></div>
  </form></Modal>;
}
