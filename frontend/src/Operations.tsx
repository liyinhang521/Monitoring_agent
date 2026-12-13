import { useEffect, useState, type FormEvent } from 'react';
import { Check, ChevronRight, RefreshCw } from 'lucide-react';
import { del, post, put, usePoll } from './api';
import { dateText, nameOf, object, statusText } from './format';
import type { Alert, AlertDetails, Approval, RecordData, Robot, Settings, User } from './types';
import { ActionButton, Empty, ErrorNotice, Field, JsonDetails, Loading, Saved } from './ui';

const alertStates: Record<string, string> = { OPEN: '发现异常', REPAIRING: '正在修正', FAILED: '修正失败', NEEDS_CENTRAL_ACTION: '等待批复', RESOLVED: '已恢复', CLOSED: '已结束', ACKNOWLEDGED: '待处理' };
const closed = (a: Alert) => ['RESOLVED', 'CLOSED'].includes(a.status ?? '');
const errorText = (e: unknown) => e instanceof Error ? e.message : '操作失败，请重试';

function monitorCondition(d: RecordData) {
  switch (d.type) {
    case 'interval': return `每 ${d.interval_seconds ?? '—'} 秒执行`;
    case 'daily': return `每天 ${d.time_of_day ?? '—'}（${d.timezone ?? '任务时区'}）`;
    case 'condition': return `CPU 达到 ${d.threshold ?? '—'}%，持续 ${d.duration_seconds ?? 0} 秒；恢复阈值 ${d.recovery_threshold ?? '—'}%`;
    case 'file_change': return `文件变化：${d.path ?? '—'}`;
    case 'service_state': return `服务 ${d.service_name ?? '—'} 进入${d.target_status === 'stopped' ? '停止' : '运行'}状态`;
    case 'task_result': return `来源任务${d.outcome === 'error' ? '执行失败' : '执行成功'}时触发`;
    default: return '规则尚未确认';
  }
}

const toolLabels: Record<string, string> = { 'cpu.sample': 'CPU 采样', 'process.list': '进程查询', 'service.status': '服务状态', 'file.inventory': '文件清单', 'log.tail': '日志读取', 'file.read': '文件读取', 'file.write': '文件写入', 'command.run': '命令执行', 'service.control': '服务操作', 'desktop.launch': '桌面启动', 'computer.reboot': '电脑重启' };

function AlertMonitoringDetails({ alert }: { alert: Alert }) {
  const poll = usePoll<AlertDetails>(`/alerts/${encodeURIComponent(alert.id)}`);
  const detail = poll.data; const task = detail?.monitor?.task; const assignment = detail?.monitor?.assignment;
  return <section className="alert-monitor-details" id={`monitor-${alert.id}`} aria-label="监控详情">
    <dl className="monitor-description">
      <dt>警告类型</dt><dd>{alert.title || '执行异常'}</dd>
      <dt>异常原因</dt><dd>{alert.reason || alert.message || '尚未报告具体原因'}</dd>
      {!!alert.recovery_reason && <><dt>{alert.status === 'CLOSED' ? '结束说明' : '恢复结果'}</dt><dd className="recovery-text">{alert.recovery_reason}</dd></>}
      {task && <><dt>监控目标</dt><dd>{task.prompt}</dd><dt>任务状态</dt><dd>{statusText(assignment?.status || task.status)}</dd></>}
      {!!detail?.request && <><dt>对话目标</dt><dd>{detail.request}</dd></>}
      {detail?.robot && <><dt>设备状态</dt><dd>{statusText(detail.robot.status)} · 最近心跳 {dateText(detail.robot.last_seen)}</dd></>}
    </dl>
    <ErrorNotice message={poll.error} onRetry={poll.refresh} />
    {poll.loading && !detail ? <Loading /> : detail && <>
      <h3>监控规则</h3>
      {!detail.monitor?.triggers?.length ? <p className="muted">{task ? '当前没有已登记的监控规则。' : '这条警告未关联可查看的持续监控任务。'}</p> : <div className="monitor-rule-list">{detail.monitor.triggers.map(t => <div className="monitor-rule" key={t.id}><div><strong>{String(t.definition.name || '监控规则')}</strong><p>{monitorCondition(t.definition)}</p></div><span>{statusText(t.reported_state || t.desired_state)}</span><span>最近触发：{dateText(t.last_fire_at)}</span></div>)}</div>}
      <h3>最近执行结果</h3>
      {!detail.results?.length ? <p className="muted">尚无可查看的执行结果。</p> : <div className="monitor-results">{detail.results.map(record => {
        const tools = Array.isArray(record.data.tool_results) ? record.data.tool_results.map(r => toolLabels[String(object(r).tool)] || String(object(r).tool || '采集结果')) : [];
        return <div className="monitor-result" key={record.id}><div className="monitor-result-heading"><strong>{statusText(record.data.outcome)}</strong><time>{dateText(record.data.finished_at || record.received_at || record.created_at)}</time></div><p>{String(record.data.error || tools.join('、') || '查看采集数据了解本次执行')}</p><JsonDetails data={record.data} label="查看采集数据" /></div>;
      })}</div>}
      <div className="inline-actions">{task && <button className="text-button" onClick={() => { window.location.hash = `tasks/${task.id}`; }}>查看完整任务</button>}{detail.conversation_id && <button className="text-button" onClick={() => { window.location.hash = `chat/${detail.conversation_id}`; }}>查看关联对话</button>}{!!alert.run_id && <button className="text-button" onClick={() => { window.location.hash = 'approvals'; }}>查看批复</button>}</div>
    </>}
  </section>;
}

export function OperationsAlerts({ robots, user }: { robots: Robot[]; user: User }) {
  const poll = usePoll<Alert[]>('/alerts');
  const [filter, setFilter] = useState('active'); const [busy, setBusy] = useState(''); const [error, setError] = useState(''); const [expanded, setExpanded] = useState('');
  const rows = (poll.data ?? []).filter(a => filter === 'all' || (filter === 'active' ? !closed(a) : closed(a)));
  useEffect(() => { if (expanded && poll.data && !poll.data.some(a => a.id === expanded && (filter === 'all' || (filter === 'active' ? !closed(a) : closed(a))))) setExpanded(''); }, [expanded, filter, poll.data]);
  async function acknowledge(id: string) { setBusy(id); setError(''); try { await post(`/alerts/${encodeURIComponent(id)}/ack`); poll.refresh(); } catch (e) { setError(errorText(e)); } finally { setBusy(''); } }
  async function remove(alert: Alert) {
    if (!window.confirm(`删除这条警告后不可恢复，确定删除「${alert.task_title || alert.title || '执行异常'}」吗？`)) return;
    setBusy(alert.id); setError('');
    try { await del(`/alerts/${encodeURIComponent(alert.id)}`); if (expanded === alert.id) setExpanded(''); poll.refresh(); }
    catch (e) { setError(errorText(e)); }
    finally { setBusy(''); }
  }
  const deletable = (a: Alert) => Boolean(a.acknowledged) || closed(a);
  const canOperate = ['admin', 'owner', 'approver'].includes(user.role);
  return <section className="operations-page">
    <header className="directory-header"><div><h1>警告</h1><p>按机器查看监控异常，点击标题查看详情。恢复后自动移入历史记录；已确认或已恢复的警告可以删除。</p></div><button className="icon-button" aria-label="刷新警告" onClick={poll.refresh}><RefreshCw size={17} /></button></header>
    <div className="filter-tabs">{[['active', '待处理'], ['resolved', '已恢复 / 已结束'], ['all', '全部']].map(([id, name]) => <button key={id} className={filter === id ? 'selected' : ''} onClick={() => setFilter(id)}>{name}</button>)}</div>
    <ErrorNotice message={poll.error || error} onRetry={poll.refresh} />
    {poll.loading && !poll.data ? <Loading /> : !rows.length ? <Empty title="当前没有符合条件的警告">机器人会主动上报异常，中台同时检查连接和任务运行情况。</Empty> : <div className="operations-list">{rows.map(a => {
      const machine = robots.find(r => r.id === a.robot_id)?.hostname || a.robot_name || (a.robot_id ? nameOf(a.robot_id, robots) : '中台');
      const title = a.task_title || a.title || '执行异常'; const open = expanded === a.id;
      return <article className="operations-row alert-row" key={a.id}>
        <div className="alert-summary"><button type="button" className="alert-summary-button" aria-label={`查看监控详情 ${machine} ${title}`} aria-expanded={open} aria-controls={`monitor-${a.id}`} onClick={() => setExpanded(open ? '' : a.id)}>
          <span className="operations-target"><strong>{machine}</strong></span>
          <span className="alert-heading"><strong>{title}</strong>{a.task_title && a.title && a.title !== title && <small>{a.title}</small>}</span>
          <span className={`incident-state ${closed(a) ? 'resolved' : a.status === 'FAILED' ? 'failed' : ''}`}><strong>{alertStates[a.status ?? 'OPEN'] || '待处理'}</strong><span>{a.acknowledged || a.status === 'ACKNOWLEDGED' ? '人工已确认' : '尚未确认'}</span></span>
          <time>{dateText(String(a.recovered_at || a.last_seen || a.created_at || ''))}</time><ChevronRight size={16} className={open ? 'expanded' : ''} aria-hidden="true" />
        </button><div className="alert-summary-actions">{canOperate && !closed(a) && !a.acknowledged && a.status !== 'ACKNOWLEDGED' && <ActionButton className="button small" disabled={!!busy} busy={busy === a.id} onClick={() => void acknowledge(a.id)}><Check size={14} />确认</ActionButton>}{canOperate && deletable(a) && <ActionButton className="button small danger-button" disabled={!!busy} busy={busy === a.id} onClick={() => void remove(a)}>删除</ActionButton>}</div></div>
        {open && <AlertMonitoringDetails alert={a} />}
      </article>;
    })}</div>}
  </section>;
}

export function OperationsApprovals({ robots, user }: { robots: Robot[]; user: User }) {
  const poll = usePoll<Approval[]>('/approvals');
  const [filter, setFilter] = useState('PENDING'); const [busy, setBusy] = useState(''); const [error, setError] = useState('');
  const canDecide = ['admin', 'approver'].includes(user.role);
  const rows = (poll.data ?? []).filter(a => filter === 'all' || a.status === filter);
  async function decide(a: Approval, decision: 'approve' | 'reject') { setBusy(a.id); setError(''); try { await post(`/approvals/${encodeURIComponent(a.id)}/decision`, { decision }); poll.refresh(); } catch (e) { setError(errorText(e)); } finally { setBusy(''); } }
  return <section className="operations-page">
    <header className="directory-header"><div><h1>批复</h1><p>集中处理机器人提出的申请，并将决定反馈给机器人。</p></div><button className="icon-button" aria-label="刷新批复" onClick={poll.refresh}><RefreshCw size={17} /></button></header>
    <div className="filter-tabs">{[['PENDING', '待批复'], ['APPROVED', '已同意'], ['REJECTED', '已拒绝'], ['all', '全部']].map(([id, name]) => <button key={id} className={filter === id ? 'selected' : ''} onClick={() => setFilter(id)}>{name}</button>)}</div>
    <ErrorNotice message={poll.error || error} onRetry={poll.refresh} />
    {poll.loading && !poll.data ? <Loading /> : !rows.length ? <Empty title="当前没有符合条件的批复">需要中台处理的事项会自动进入这里。</Empty> : <div className="operations-list">{rows.map(a => <article className="operations-row approval-row" key={a.id}>
      <div className="operations-target"><strong>{a.robot_id ? nameOf(a.robot_id, robots) : '中台'}</strong></div>
      <div className="operations-description"><h2>{a.title}</h2><p>{a.reason}</p><p>{String(a.action || '按现有任务范围继续处理')}</p><div className="inline-actions">{!!a.task_id && <button className="text-button" onClick={() => { window.location.hash = `tasks/${a.task_id}`; }}>查看任务</button>}{!!a.conversation_id && <button className="text-button" onClick={() => { window.location.hash = `chat/${a.conversation_id}`; }}>查看对话</button>}</div></div>
      <strong className="incident-state">{a.status === 'PENDING' ? '等待批复' : a.status === 'APPROVED' ? '已同意' : '已拒绝'}</strong><time>{dateText(a.created_at)}</time>
      <div className="approval-decisions">{canDecide && a.status === 'PENDING' && <><ActionButton className="button small" busy={busy === a.id} disabled={!!busy} onClick={() => void decide(a, 'reject')}>拒绝</ActionButton><ActionButton className="button primary small" disabled={!!busy} onClick={() => void decide(a, 'approve')}>{a.kind === 'agent_run' ? '同意重试' : '同意'}</ActionButton></>}</div>
    </article>)}</div>}
  </section>;
}

interface Notification { id: string; subject: string; status: string; attempts: number; created_at: string; error: string }
const mailStates: Record<string, string> = { PENDING: '等待发送', SENDING: '正在发送', SENT: '已发送', RETRY: '准备重试', FAILED: '发送失败', OUTCOME_UNKNOWN: '发送结果待确认' };

export function EmailSettings({ settings, refresh }: { settings?: Settings; refresh: () => void }) {
  const records = usePoll<Notification[]>('/notifications', 5000);
  const [form, setForm] = useState({ mail_enabled: false, smtp_host: '', smtp_port: 587, smtp_security: 'starttls', smtp_username: '', mail_from: '', heartbeat_timeout_seconds: 90, task_timeout_seconds: 180 });
  const [recipients, setRecipients] = useState(''); const [password, setPassword] = useState(''); const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false); const [error, setError] = useState(''); const [saved, setSaved] = useState(false);
  useEffect(() => { if (settings && !loaded) { setForm({ mail_enabled: settings.mail_enabled ?? false, smtp_host: settings.smtp_host ?? '', smtp_port: settings.smtp_port ?? 587, smtp_security: settings.smtp_security ?? 'starttls', smtp_username: settings.smtp_username ?? '', mail_from: settings.mail_from ?? '', heartbeat_timeout_seconds: settings.heartbeat_timeout_seconds ?? 90, task_timeout_seconds: settings.task_timeout_seconds ?? 180 }); setRecipients((settings.mail_recipients ?? []).join('\n')); setLoaded(true); } }, [settings, loaded]);
  async function save(e: FormEvent) { e.preventDefault(); if (!settings || busy) return; setBusy(true); setError(''); setSaved(false); try { await put('/settings', { model_base_url: settings.model_base_url, model_name: settings.model_name, ...form, mail_recipients: recipients.split(/[\s,;]+/).filter(Boolean), ...(password ? { smtp_password: password } : {}) }); setPassword(''); setSaved(true); refresh(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); } }
  async function retry(id: string) { setBusy(true); setError(''); try { await post(`/notifications/${encodeURIComponent(id)}/retry`); records.refresh(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); } }
  return <section className="mail-settings">
    <h2>自主监控与邮件提醒</h2><p className="muted">发现异常时提醒，验证恢复后再报告结果。</p>
    <form onSubmit={e => void save(e)} className="form-stack">
      <div className="form-grid"><Field label="心跳超时（秒）"><input type="number" min={30} max={3600} required value={form.heartbeat_timeout_seconds} onChange={e => setForm({ ...form, heartbeat_timeout_seconds: Number(e.target.value) })} /></Field><Field label="任务结果超时（秒）" hint="定时任务同时考虑自身执行周期。"><input type="number" min={60} max={86400} required value={form.task_timeout_seconds} onChange={e => setForm({ ...form, task_timeout_seconds: Number(e.target.value) })} /></Field></div>
      <label className="mail-enabled"><input type="checkbox" checked={form.mail_enabled} onChange={e => setForm({ ...form, mail_enabled: e.target.checked })} />启用邮件提醒</label>
      <div className="form-grid"><Field label="SMTP 地址"><input required={form.mail_enabled} value={form.smtp_host} onChange={e => setForm({ ...form, smtp_host: e.target.value })} /></Field><Field label="端口"><input type="number" min={1} max={65535} required value={form.smtp_port} onChange={e => setForm({ ...form, smtp_port: Number(e.target.value) })} /></Field><Field label="连接方式"><select value={form.smtp_security} onChange={e => setForm({ ...form, smtp_security: e.target.value })}><option value="starttls">STARTTLS</option><option value="ssl">SSL / TLS</option><option value="plain">内网邮件中继</option></select></Field><Field label="发件人"><input type="email" required={form.mail_enabled} value={form.mail_from} onChange={e => setForm({ ...form, mail_from: e.target.value })} /></Field><Field label="登录账号"><input autoComplete="off" value={form.smtp_username} onChange={e => setForm({ ...form, smtp_username: e.target.value })} /></Field><Field label="登录密码" hint={settings?.smtp_password_configured ? '已保存密码，留空保留。' : '使用中继服务时可留空。'}><input type="password" autoComplete="new-password" value={password} onChange={e => setPassword(e.target.value)} /></Field></div>
      <Field label="收件人" hint="每行填写一个邮箱，或使用逗号分隔。"><textarea rows={3} required={form.mail_enabled} value={recipients} onChange={e => setRecipients(e.target.value)} /></Field>
      <ErrorNotice message={error} />{saved && <Saved>监控与邮件设置已保存。</Saved>}<ActionButton className="button primary" type="submit" busy={busy} disabled={!loaded}>保存监控与邮件设置</ActionButton>
    </form>
    <h3>邮件发送记录</h3><ErrorNotice message={records.error} onRetry={records.refresh} />{!records.data?.length ? <p className="muted">尚无发送记录。</p> : <div className="mail-records">{records.data.map(row => <div key={row.id}><span>{row.subject}</span><strong>{mailStates[row.status] || row.status}</strong><time>{dateText(row.created_at)}</time>{['FAILED', 'OUTCOME_UNKNOWN'].includes(row.status) && <ActionButton className="text-button" busy={busy} onClick={() => void retry(row.id)}>重新发送</ActionButton>}</div>)}</div>}
  </section>;
}
