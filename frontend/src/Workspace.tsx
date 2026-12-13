import { useEffect, useRef, useState, type FormEvent } from 'react';
import { AtSign, Bot, Pause, Play, ChevronDown, ChevronRight, MessageSquare, Plus, Send, Square, Users } from 'lucide-react';
import { post, usePoll } from './api';
import type { AgentRun, ChatReply, Conversation, Robot, Task, Execution, User } from './types';
import { cpuSamples, dateText, latestRecords, object, statusText, taskDisplayState } from './format';
import { ActionButton, Empty, ErrorNotice, Loading } from './ui';
import { RebootLogin } from './RebootLogin';
import { RebootConfirmation, PendingRebootActions } from './RebootConfirmation';
import { MarkdownReply } from './MarkdownReply';
import { HistoryLink } from './TaskHistory';
import { TaskActions } from './TaskActions';

const finalStates = new Set(['COMPLETED', 'CANCELLED', 'NEEDS_CENTRAL_ACTION', 'FAILED', 'COMMAND_SUBMITTED']);
const toolNames: Record<string, string> = {
  'cpu.sample': 'CPU 采样', 'process.list': '进程查询', 'service.status': '服务状态', 'file.inventory': '文件清单',
  'log.tail': '日志尾部', 'file.read': '读取文件', 'file.write': '写入文件', 'command.run': '执行命令',
  'service.control': '服务控制', 'desktop.launch': '桌面启动', 'computer.reboot': '重启电脑',
};
const stepStates: Record<string, string> = { PENDING: '等待执行', CLAIMED: '已领取', SUCCESS: '已完成', FAILED: '未完成', ERROR: '未完成' };
function errorText(e: unknown) { return e instanceof Error ? e.message : '操作失败，请重试'; }

export function WorkspaceChat({ robots, robotsReady, user, initialId, openTasks, modelConfigured, refreshSessions }: { robots: Robot[]; robotsReady: boolean; user: User; initialId?: string; openTasks: () => void; refreshSessions: () => void; modelConfigured: boolean }) {
  const [id, setId] = useState<string>();
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [mentionIndex, setMentionIndex] = useState(0);
  const [active, setActive] = useState(false);
  const [picker, setPicker] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const requestId = useRef<string | undefined>(undefined);
  const lastMentionTarget = useRef<string | undefined>(undefined);
  const live = robots.filter(r => !r.revoked);
  const resolvingTarget = !!initialId && !robotsReady;
  useEffect(() => {
    if (!initialId) { setId(undefined); return; }
    if (!robotsReady) return;
    const robot = robots.find(r => r.id === initialId);
    if (robot) { if (lastMentionTarget.current !== initialId) { setMessage(`@${robot.profile?.alias ?? robot.name} `); setId(undefined); lastMentionTarget.current = initialId; } }
    else setId(initialId);
  }, [initialId, robots, robotsReady]);
  const match = message.match(/(?:^|\s)@([^\s@]*)$/);
  const choices = [{ alias: 'All', name: '全部机器人', status: `${live.length} 个机器人` }, ...live.map(r => ({ alias: r.profile?.alias ?? r.name, name: r.name && r.name !== r.hostname ? `${r.name} · ${r.hostname}` : r.hostname || r.name, status: r.status === 'ONLINE' ? '在线' : '离线' }))].filter(r => !match || r.alias.toLowerCase().includes(match[1].toLowerCase()) || r.name.includes(match[1]));
  const showChoices = picker || !!match;
  useEffect(() => setMentionIndex(0), [match?.[1], picker]);
  function choose(alias: string) {
    setMessage(value => match ? value.replace(/@[^\s@]*$/, `@${alias} `) : `${value}${value && !/\s$/.test(value) ? ' ' : ''}@${alias} `);
    requestId.current = undefined; setPicker(false); input.current?.focus();
  }
  function select(value?: string) { setId(value); setError(''); setMessage(''); setActive(false); requestId.current = undefined; window.location.hash = value ? `chat/${value}` : 'chat'; }
  async function send(e: FormEvent) {
    e.preventDefault(); if (!message.trim() || busy || active) return;
    setBusy(true); setError(''); requestId.current ??= crypto.randomUUID();
    try {
      const result = await post<ChatReply>('/chat', { target: 'leader', message: message.trim(), conversation_id: id, request_id: requestId.current, agent_mode: true });
      setId(result.conversation_id); setMessage(''); requestId.current = undefined; setActive((result.runs ?? []).some(r => !finalStates.has(r.status)));
      window.location.hash = `chat/${result.conversation_id}`; refreshSessions();
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }
  return <div className="workspace-chat">
    <section className="workspace-thread">
      <header className="thread-header"><div><h1>聊天</h1><span>中台协调，机器人自主处理</span></div><div className="inline-actions"><button className="button small" onClick={openTasks}>持续任务</button></div></header>
      <div className="thread-scroll">
        {id ? <ConversationMessages key={id} id={id} user={user} onActive={setActive} /> : <div className="workspace-welcome"><span className="welcome-bot"><Bot size={34} /></span><h2>把任务交给你的机器人</h2><p>直接提问，或用 <b>@机器名</b> 指定助手。<br />输入 <b>@All</b>，让全部机器人同时处理。</p><div className="welcome-actions"><button onClick={() => { setMessage('@All 检查当前电脑状态，给出需要关注的问题'); input.current?.focus(); }}><Users size={18} /><span>检查全部电脑</span></button><button onClick={() => { setMessage('@All 每分钟监控 CPU，创建持续任务'); input.current?.focus(); }}><MessageSquare size={18} /><span>开始持续监控</span></button></div>{!live.length && <p>开始前，在左侧机器人页生成密钥，连接你的第一台机器。</p>}</div>}
      </div>
      <div className="workspace-compose">
        {!modelConfigured && <p className="compose-notice">请在设置中配置并测试模型连接，启用机器人任务理解能力。</p>}
        <ErrorNotice message={error} />
        <form onSubmit={send}>
          <div className="mention-container">{showChoices && <div className="mention-menu" role="listbox" aria-label="选择机器人">{!choices.length ? <p>没有匹配的机器人</p> : choices.map((r, i) => <button type="button" role="option" aria-selected={i === mentionIndex} className={i === mentionIndex ? 'selected' : ''} key={r.alias} onMouseDown={e => e.preventDefault()} onClick={() => choose(r.alias)}><AtSign size={15} /><span><b>{r.alias}</b><small>{r.name}</small></span><small>{r.status}</small></button>)}</div>}</div>
          <textarea ref={input} disabled={resolvingTarget} aria-label="对话消息" placeholder="输入任务，使用 @ 选择机器人或 @All 发送给全部机器人…" maxLength={12000} value={message} rows={3} onChange={e => { setMessage(e.target.value); requestId.current = undefined; setError(''); }} onKeyDown={e => {
            if (e.nativeEvent.isComposing) return;
            if (showChoices && choices.length && ['ArrowDown', 'ArrowUp', 'Enter', 'Escape'].includes(e.key)) {
              e.preventDefault();
              if (e.key === 'Enter') choose(choices[mentionIndex % choices.length].alias);
              else if (e.key === 'Escape') { setPicker(false); setMessage(v => v + ' '); }
              else setMentionIndex(v => (v + (e.key === 'ArrowDown' ? 1 : choices.length - 1)) % choices.length);
            } else if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); e.currentTarget.form?.requestSubmit(); }
          }} />
          <div className="compose-controls"><button className="button small mention-trigger" type="button" aria-label="选择机器人" onClick={() => { setPicker(v => !v); input.current?.focus(); }}><AtSign size={15} />选择机器人<ChevronDown size={12} /></button><span>{active ? '本轮仍在处理，可停止后发送新任务' : 'Enter 发送 · Shift+Enter 换行'}</span><ActionButton className="button primary" type="submit" busy={busy} disabled={!message.trim() || active}><Send size={16} />发送</ActionButton></div>
        </form>
      </div>
    </section>
  </div>;
}

function ConversationMessages({ id, user, onActive }: { id: string; user: User; onActive: (value: boolean) => void }) {
  const poll = usePoll<Conversation>(`/conversations/${id}`);
  const anchor = useRef<HTMLDivElement>(null);
  const last = useRef('');
  useEffect(() => { onActive((poll.data?.runs ?? []).some(r => !finalStates.has(r.status))); }, [poll.data, onActive]);
  useEffect(() => {
    const key = `${poll.data?.messages?.length}:${poll.data?.runs?.map(r => r.status).join(':')}`;
    if (key !== last.current) { anchor.current?.scrollIntoView({ block: 'end' }); last.current = key; }
  }, [poll.data]);
  if (poll.loading && !poll.data) return <Loading />;
  return <div className="conversation-messages"><ErrorNotice message={poll.error} onRetry={poll.refresh} />{poll.data?.messages?.map((m, i) => <div key={m.id ?? i}>
    <article className={`workspace-message ${m.role}`}><span className="workspace-avatar">{m.role === 'user' ? user.username.slice(0, 1).toUpperCase() : <Bot size={18} />}</span><div><strong>{m.role === 'user' ? '你' : m.robot_name || '中台'}</strong>{m.role === 'user' ? <p>{m.content}</p> : <MarkdownReply content={m.content} />}</div></article>
    {m.run_ids && <div className={`agent-replies ${m.run_ids.length > 1 ? 'multiple' : ''}`}>{m.run_ids.map(runId => { const run = poll.data?.runs?.find(r => r.id === runId); return run && <RunCard key={runId} run={run} user={user} refresh={poll.refresh} />; })}</div>}
  </div>)}<div ref={anchor} /></div>;
}

function RunCard({ run, user, refresh }: { run: AgentRun; user: User; refresh: () => void }) {
  const [error, setError] = useState(''); const [busy, setBusy] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const active = !finalStates.has(run.status);
  async function stop() { setBusy(true); setError(''); try { await post(`/agent-runs/${run.id}/cancel`); refresh(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); } }
  return <article className="workspace-message assistant agent-reply"><span className="workspace-avatar"><Bot size={18} /></span><div><div className="agent-answer-heading"><strong>{run.robot_name}</strong>{active && <ActionButton className="icon-button" aria-label={`停止 ${run.robot_name} 的本轮任务`} busy={busy} onClick={() => void stop()}><Square size={13} /></ActionButton>}</div>{run.steps?.length ? <details className="run-trace"><summary>思考过程 · {run.steps.length} 步<ChevronRight size={14} /></summary><ol>{run.steps.map(step => <li key={step.command_id}><span className="trace-step"><strong>{toolNames[step.tool] ?? step.tool}</strong><em className={step.status === 'SUCCESS' ? 'trace-ok' : step.status === 'FAILED' ? 'trace-fail' : ''}>{stepStates[step.status] ?? step.status}</em></span>{step.reason && <p>{step.reason}</p>}{step.error && <p className="trace-fail">{step.error}</p>}</li>)}</ol></details> : null}{active ? <p className="agent-working">{run.status === 'WAITING_DEVICE' ? '等待机器重新连接…' : '正在处理你的请求…'}</p> : <MarkdownReply content={run.reply || '处理已结束。'} />}{run.status === 'NEEDS_CENTRAL_ACTION' && <button className="text-button" onClick={() => { window.location.hash = 'approvals'; }}>查看批复</button>}{run.task_id && <button className="text-button" onClick={() => { window.location.hash = `tasks/${run.task_id}`; }}>查看持续任务</button>}{run.command && <button className="text-button" onClick={() => { window.location.hash = `tasks/${run.command!.task_id}`; }}>查看任务记录</button>}{run.command?.status === 'AWAITING_CONFIRMATION' && ['admin', 'approver'].includes(user.role) && <button className="text-button" onClick={() => setConfirmOpen(true)}>确认强制重启</button>}{confirmOpen && run.command?.status === 'AWAITING_CONFIRMATION' && <RebootConfirmation command={run.command} hostname={run.robot_name} onClose={() => setConfirmOpen(false)} refresh={refresh} />}{run.command && ['AWAITING_CONFIGURATION', 'AWAITING_CONFIRMATION'].includes(run.command.status) && ['admin', 'approver'].includes(user.role) && <>{run.command?.status === 'AWAITING_CONFIGURATION' && <button className="text-button" onClick={() => setLoginOpen(true)}>配置本次自动登录</button>}<ActionButton className="text-button" busy={busy} onClick={async () => { setBusy(true); try { await post(`/reboots/${run.command!.operation_id}/cancel`); refresh(); } catch (e) { setError(errorText(e)); } finally { setBusy(false); } }}>取消本次重启</ActionButton></>}{loginOpen && run.command?.status === 'AWAITING_CONFIGURATION' && <RebootLogin command={run.command} hostname={run.robot_name} onClose={() => setLoginOpen(false)} refresh={refresh} />}<ErrorNotice message={error} /></div></article>;
}

export function PersistentTasks({ robots, tasks, user, onRegister, onCreate, refresh, error, initialId }: { robots: Robot[]; tasks: Task[]; user: User; onRegister: () => void; onCreate: () => void; refresh: () => void; error: string; initialId?: string }) {
  const [search, setSearch] = useState(''); const [selected, setSelected] = useState<string>(); const [actionError, setActionError] = useState('');
  const [selectedRobot, setSelectedRobot] = useState<string>();
  useEffect(() => { setSelected(initialId); setSelectedRobot(undefined); }, [initialId]);
  function toggle(taskId: string, robotId: string) { setSelected(selected === taskId && (!selectedRobot || selectedRobot === robotId) ? undefined : taskId); setSelectedRobot(robotId); }
  const machines = robots.filter(r => !r.revoked && `${r.hostname} ${r.profile?.alias ?? ''}`.toLowerCase().includes(search.toLowerCase()));
  return <div className="persistent-page"><header className="directory-header"><div><h1>持续任务</h1><p>在对话中让机器人创建任务，这里按机器查看执行情况。</p></div><div className="inline-actions"><HistoryLink />{['admin','owner','approver'].includes(user.role) && <button className="button small" onClick={onCreate}>创建任务</button>}{user.role === 'admin' && <button className="button" onClick={onRegister}><Plus size={16} />连接机器</button>}</div></header><ErrorNotice message={error || actionError} onRetry={refresh} /><input className="robot-search" aria-label="搜索机器" placeholder="搜索机器名…" value={search} onChange={e => setSearch(e.target.value)} />
    {!machines.length ? <Empty title={robots.some(r => !r.revoked) ? '没有匹配的机器' : '还没有机器接入'}>连接后即可直接对话，无需额外配置。</Empty> : <div className="machine-task-list">{machines.map(robot => {
      const rows = tasks.filter(task => task.robot_ids.includes(robot.id));
      return <section className="machine-task-group" key={robot.id}><header><div className="machine-task-name"><Bot size={20} /><h2>{robot.name || robot.hostname}</h2><span className={`machine-online ${robot.status === 'ONLINE' ? 'online' : ''}`}>{robot.status === 'ONLINE' ? '在线' : '离线'}</span></div><button className="text-button" onClick={() => { window.location.hash = `chat/${robot.id}`; }}>与机器对话</button></header><span className="machine-alias">@{robot.profile?.alias ?? robot.hostname}</span>
        {!rows.length ? <div className="machine-task-empty">暂无持续任务。<button className="text-button" onClick={() => { window.location.hash = `chat/${robot.id}`; }}>告诉机器人需要持续做什么</button></div> : <div className="persistent-task-rows">{rows.map(task => <div className="persistent-task-item" key={task.id}><div className="persistent-task-row"><button className="persistent-task-title" onClick={() => toggle(task.id, robot.id)}><strong>{task.title}</strong><span>{task.prompt}</span></button><span className="persistent-task-state">{statusText(taskDisplayState(task))}</span><div className="persistent-task-actions"><TaskActions task={task} user={user} refresh={refresh} reportError={setActionError} onDeleted={() => { if (selected === task.id) setSelected(undefined); }} /><button className="icon-button" aria-label={`查看 ${task.title}`} onClick={() => toggle(task.id, robot.id)}><ChevronDown size={16} /></button></div></div>{selected === task.id && (!selectedRobot || selectedRobot === robot.id) && <TaskResults task={task} user={user} robots={robots} robotId={robot.id} />}</div>)}</div>}
      </section>;
    })}</div>}
  </div>;
}

function TaskResults({ task, user, robots, robotId }: { task: Task; user: User; robots: Robot[]; robotId: string }) {
  const poll = usePoll<Execution[]>(`/tasks/${encodeURIComponent(task.id)}/results?robot_id=${encodeURIComponent(robotId)}&limit=5`, 5000);
  const records = latestRecords(poll.data ?? []);
  return <div className="persistent-task-results"><div className="inline-actions"><h3>最近执行结果</h3><HistoryLink robot={robotId} task={task.id} label="查看完整历史" /></div><ErrorNotice message={poll.error} onRetry={poll.refresh} />{poll.loading && !poll.data ? <Loading /> : !records.length ? <p className="muted">当前保留期内还没有这台机器的执行结果。</p> : records.map(record => {
    const sample = cpuSamples([record]).at(-1); const data = object(record.data);
    const reboot = (Array.isArray(data.tool_results) ? data.tool_results : []).map(object).find(r => r.tool === 'computer.reboot');
    const command = reboot ? object(reboot.data) : undefined;
    const summary = command ? typeof command.error === 'string' && command.error ? command.error : `重启指令：${statusText(command.status)}` : sample ? `CPU 使用率 ${sample.value.toFixed(1)}%` : typeof data.summary === 'string' ? data.summary : typeof data.error === 'string' ? data.error : data.outcome === 'success' ? '任务执行成功。' : '本次执行未完成。';
    return <div className="persistent-result" key={record.id}><p>{summary}</p>{command && typeof command.operation_id === 'string' && <PendingRebootActions operationId={command.operation_id} status={String(command.status)} hostname={robots.find(r => r.id === record.robot_id)?.name || '目标电脑'} canControl={['admin', 'approver'].includes(user.role)} refresh={poll.refresh} />}{command?.auto_login_once === true && <p>目标桌面：{command.desktop_verified === true ? '已核验' : '未核验'} · 临时登录配置：{command.login_cleanup === 'CLEARED' ? '已清理' : command.login_cleanup === 'FAILED' ? '清理失败，机器人持续重试' : command.login_cleanup === 'NOT_CONFIGURED' ? '未设置' : '待清理'}</p>}<time>{dateText(String(data.finished_at ?? record.received_at ?? record.created_at ?? ''))}</time></div>;
  })}</div>;
}
