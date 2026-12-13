import { useEffect, useState } from 'react';
import { ArrowLeft, History } from 'lucide-react';
import { api } from './api';
import { dateText, eventText, statusText } from './format';
import type { Robot } from './types';
import { Empty, ErrorNotice, Loading, Modal } from './ui';

interface Entry {
  key: string; title: string; robot?: string; time: string; type: string; status?: string;
  archived: boolean; task_id?: string; occurrence_id?: string; detail?: Record<string, unknown>;
}
interface Page { items: Entry[]; next_cursor: number | null; retention_days: number }
const labels: Record<string, string> = { ...eventText, task_created: '任务已创建', task_deleted: '任务已删除',
  task_control: '任务控制', trigger_registered: '执行规则已登记', trigger_recovered: '触发条件已恢复',
  repair_completed: '修复完成', reboot_authorized: '重启已授权', approval_decision: '批复决定',
  chat_tool: '对话指令', reboot_force_confirmed: '重启已确认', plan_validation_failed: '规划校验失败' };
const states: Record<string, string> = { pause: '暂停', start: '启动', stop: '停止', resume: '继续',
  CLAIMED: '机器人已领取', not_executed: '未执行', PENDING: '等待领取' };

export function historyHash(task?: string, robot?: string) {
  const q = new URLSearchParams();
  if (task) q.set('task_id', task);
  if (robot) q.set('robot_id', robot);
  return `#history${q.size ? '/' + encodeURIComponent(q.toString()) : ''}`;
}
export function HistoryLink({ task, robot, label = '查看执行历史' }: { task?: string; robot?: string; label?: string }) {
  return <a className="button small" href={historyHash(task, robot)}><History size={16} />{label}</a>;
}
function useHistoryData<T>(path: string) {
  const [version, setVersion] = useState(0);
  const [value, setValue] = useState<{ path: string; data?: T; error?: string }>();
  useEffect(() => {
    const controller = new AbortController();
    api<T>(path, { signal: controller.signal }).then(data => {
      if (!controller.signal.aborted) setValue({ path, data });
    }).catch(e => { if (!controller.signal.aborted) setValue({ path, error: e instanceof Error ? e.message : '读取历史失败' }); });
    return () => controller.abort();
  }, [path, version]);
  return { data: value?.path === path ? value.data : undefined, error: value?.path === path ? value.error : '',
    refresh: () => { setValue(undefined); setVersion(v => v + 1); } };
}
function HistoryDetail({ entry, close, trace }: { entry: Entry; close: () => void; trace: () => void }) {
  const { data, error, refresh } = useHistoryData<Entry>(`/history/${encodeURIComponent(entry.key)}`);
  return <Modal title="执行详情" onClose={close}><div className="form-stack">
    <div><strong>{entry.title}</strong><p>{labels[entry.type] || '任务事件'} · {dateText(entry.time)}</p></div>
    <ErrorNotice message={error || ''} onRetry={refresh} />
    {data ? <><div className="field-hint">记录标识：{data.key}</div><details className="json-details"><summary>查看追踪日志</summary><pre>{JSON.stringify(data.detail, null, 2)}</pre></details>
      {data.occurrence_id && <button type="button" className="button" onClick={trace}>查看同一次执行的事件</button>}</> : !error && <Loading />}
  </div></Modal>;
}
export function TaskHistory({ initial, robots }: { initial?: string; robots: Robot[] }) {
  const init = new URLSearchParams(initial);
  const [robot, setRobot] = useState(init.get('robot_id') || '');
  const [task, setTask] = useState(init.get('task_id') || '');
  const [occurrence, setOccurrence] = useState('');
  const [pages, setPages] = useState<(number | undefined)[]>([undefined]);
  const [detail, setDetail] = useState<Entry>();
  const q = new URLSearchParams();
  if (task) q.set('task_id', task);
  if (robot) q.set('robot_id', robot);
  if (occurrence) q.set('occurrence_id', occurrence);
  const cursor = pages.at(-1); if (cursor) q.set('before', String(cursor));
  const { data, error, refresh } = useHistoryData<Page>(`/history?${q}`);
  return <section className="operations-page history-page"><a className="back-button" href="#tasks"><ArrowLeft size={16} />返回任务</a>
    <header className="directory-header"><div><h1>执行历史</h1><p>{data ? `查看最近 ${data.retention_days} 天的任务和对话指令记录。` : '按机器人查看任务和对话指令记录。'}选择一条记录可追踪执行详情。</p></div></header>
    <div className="toolbar wrap"><select aria-label="历史机器人" value={robot} onChange={e => { setRobot(e.target.value); setPages([undefined]); }}><option value="">全部机器人</option>{robots.map(r => <option key={r.id} value={r.id}>{r.name}</option>)}</select>
      {task && <button className="button small" onClick={() => { setTask(''); setOccurrence(''); setPages([undefined]); }}>清除任务筛选</button>}
      {occurrence && <button className="button small" onClick={() => { setOccurrence(''); setPages([undefined]); }}>退出单次执行追踪</button>}
      <button className="text-button" onClick={() => { setPages([undefined]); refresh(); }}>刷新历史</button></div>
    <ErrorNotice message={error || ''} onRetry={refresh} />
    {!data ? !error && <Loading /> : !data.items.length ? <Empty title="没有符合条件的历史记录">只显示保留期内、当前账号可访问的记录。</Empty> :
      <div className="history-rows">{data.items.map(e => <button key={e.key} className="history-entry" onClick={() => setDetail(e)}>
        <span><strong>{e.title}</strong><small>{e.robot || '中台'} · {labels[e.type] || '任务事件'}{e.archived ? ' · 已删除任务' : ''}</small></span>
        <span>{e.status ? states[e.status] || statusText(e.status) : '已记录'}</span><time>{dateText(e.time)}</time></button>)}</div>}
    <div className="inline-actions"><button className="button small" disabled={pages.length === 1} onClick={() => setPages(p => p.slice(0, -1))}>上一页</button>
      <span>第 {pages.length} 页</span><button className="button small" disabled={!data?.next_cursor} onClick={() => data?.next_cursor && setPages(p => [...p, data.next_cursor!])}>下一页</button></div>
    {detail && <HistoryDetail entry={detail} close={() => setDetail(undefined)} trace={() => {
      setTask(detail.task_id || ''); setOccurrence(detail.occurrence_id || ''); setPages([undefined]); setDetail(undefined);
    }} />}</section>;
}
