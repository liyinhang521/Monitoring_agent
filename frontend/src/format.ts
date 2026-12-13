import type { Execution, RecordData, Task } from './types';
const labels: Record<string, string> = { AWAITING_CONFIRMATION: '等待重启确认', AWAITING_CONFIGURATION: '等待登录配置', VERIFYING_LOGIN: '检查桌面恢复', COMPLETED: '已完成', DISPATCHED: '已下发', SUBMITTED: '已提交设备', VERIFIED: '恢复已验证', CANCELLED: '已取消', ONLINE: '在线', OFFLINE: '离线', REVOKED: '已撤销', RUNNING: '运行中', ACTIVE: '运行中', ENABLED: '已启用', PAUSED: '已暂停', DISABLED: '已停用', STOPPED: '已停止', STOP_REQUESTED: '停止待确认', PAUSE_REQUESTED: '暂停待确认', RESUME_REQUESTED: '恢复待确认', SYNC_PENDING: '同步待确认', PREPARING: '准备中', DRAFT: '草稿', VALIDATING: '验证中', PENDING: '待处理', APPROVED: '已同意', REJECTED: '已拒绝', ERROR: '异常', FAILED: '失败', SUCCESS: '成功', EXPIRED: '已过期', OUTCOME_UNKNOWN: '结果未知', ACKNOWLEDGED: '已确认', ACKED: '已确认', OPEN: '待确认', CREATED: '已创建', QUEUED: '排队中', PARTIAL: '部分运行', WAITING: '等待中', WAITING_ROBOT: '等待员工', UNAVAILABLE: '不可用', idle: '空闲', interval: '固定间隔', daily: '每日计划', condition: '指标条件', file_change: '文件变化', service_state: '服务状态', task_result: '任务结果' };
export function statusText(value: unknown) { const key = String(value ?? ''); return labels[key] ?? labels[key.toUpperCase()] ?? (key || '未上报'); }
export function tone(value: unknown): 'good' | 'warning' | 'danger' | 'neutral' { const key = String(value ?? '').toUpperCase(); if (['ONLINE', 'RUNNING', 'ACTIVE', 'ENABLED', 'APPROVED', 'SUCCESS'].includes(key)) return 'good'; if (['ERROR', 'FAILED', 'REJECTED', 'OUTCOME_UNKNOWN', 'CRITICAL', 'HIGH'].includes(key)) return 'danger'; if (['PENDING', 'SYNC_PENDING', 'STOP_REQUESTED', 'PAUSE_REQUESTED', 'RESUME_REQUESTED', 'OFFLINE', 'EXPIRED', 'WARNING', 'OPEN'].includes(key)) return 'warning'; return 'neutral'; }
export function dateText(value?: unknown) { if (!value) return '尚无记录'; const date = new Date(String(value)); return Number.isNaN(date.getTime()) ? '时间不可用' : date.toLocaleString('zh-CN', { hour12: false }); }
export function object(value: unknown): RecordData { return value && typeof value === 'object' && !Array.isArray(value) ? value as RecordData : {}; }
export function latestRecords<T extends { received_at?: string; created_at?: string }>(records: T[], limit = 5): T[] {
  const timestamp = (record: T) => Date.parse(record.received_at ?? record.created_at ?? '') || 0;
  return [...records].sort((a, b) => timestamp(b) - timestamp(a)).slice(0, limit);
}
export function nameOf(id: string | undefined, robots: { id: string; name: string }[] = []) { return robots.find(r => r.id === id)?.name ?? (id ? `${id.slice(0, 8)}…` : '平台'); }
export function taskDisplayState(task: Task): string { const desired = task.status.toUpperCase(); const states = (task.assignments ?? []).map(a => String(a.status ?? '').toUpperCase()); if (desired === 'PAUSED') return states.length && states.every(s => s === 'PAUSED') ? 'PAUSED' : 'PAUSE_REQUESTED'; if (desired === 'STOPPED') return states.length && states.every(s => s === 'STOPPED') ? 'STOPPED' : 'STOP_REQUESTED'; if (desired === 'RUNNING') { const running = states.filter(s => s === 'RUNNING').length; if (running && running === states.length) return 'RUNNING'; if (running) return 'PARTIAL'; if (states.includes('RESUME_REQUESTED')) return 'RESUME_REQUESTED'; if (states.some(s => ['ERROR', 'FAILED'].includes(s))) return 'ERROR'; return 'WAITING_ROBOT'; } return task.status; }
export interface Sample { id: string; robot_id: string; value: number; time: string; boot_id: string; window_seconds: number | null }
export function isNormalExecution(record: Execution): boolean { return record.data.execution_phase === undefined || record.data.execution_phase === 'normal'; }
export function cpuSamples(records: Execution[]): Sample[] {
  const samples: Sample[] = [];
  for (const record of records) {
    if (record.data.outcome !== 'success' || !isNormalExecution(record)) continue;
    const results = Array.isArray(record.data.tool_results) ? record.data.tool_results : [];
    for (const result of results) {
      const entry = object(result); const data = object(entry.data);
      if (entry.tool !== 'cpu.sample' || typeof data.value !== 'number' || !Number.isFinite(data.value) || data.value < 0 || data.value > 100 || data.unit !== '%' || !data.collected_at || Number.isNaN(new Date(String(data.collected_at)).getTime())) continue;
      samples.push({ id: record.id, robot_id: record.robot_id, value: data.value, time: String(data.collected_at), boot_id: String(data.boot_id ?? ''), window_seconds: typeof data.window_seconds === 'number' ? data.window_seconds : null });
    }
  }
  return samples.sort((a, b) => new Date(a.time).getTime() - new Date(b.time).getTime());
}
export const eventText: Record<string, string> = { task_control: '任务控制请求', enrollment_created: '注册凭证已生成', robot_revoked: '员工凭证已撤销', task_archived: '卡片已归档', login: '账号已登录', logout: '账号已退出', trigger_control: 'Trigger 控制请求', trigger_updated: 'Trigger 定义已更新', user_created: '中台账号已创建', user_disabled: '中台账号已停用', reboot_requested: '电脑重启已申请', reboot_cancelled: '重启请求已取消', execution_result: '执行结果', trigger_fired: '触发器已触发', trigger_skipped: '触发已跳过', trigger_error: '触发异常', task_state: '任务状态更新', reboot_state: '电脑重启状态', robot_enrolled: '员工已注册', task_created: '卡片已创建', settings_updated: '设置已更新', capability: '能力更新' };
