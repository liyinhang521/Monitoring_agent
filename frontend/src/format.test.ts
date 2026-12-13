import { describe, expect, it } from 'vitest';
import { cpuSamples, dateText, isNormalExecution, statusText, taskDisplayState } from './format';
import type { Execution, Task } from './types';

function execution(id: string, value: unknown, extra: Record<string, unknown> = {}, outcome = 'success'): Execution { return { id, robot_id: 'robot-test', type: 'execution_result', data: { outcome, tool_results: [{ tool: 'cpu.sample', data: { value, unit: '%', collected_at: '2026-12-10T10:00:00Z', window_seconds: 5, boot_id: 'boot-test', ...extra } }] } }; }
describe('真实 CPU 结果归一化', () => {
  it('保留零值及真实采样来源', () => { expect(cpuSamples([execution('zero', 0)])[0]).toEqual({ id: 'zero', robot_id: 'robot-test', value: 0, time: '2026-12-10T10:00:00Z', boot_id: 'boot-test', window_seconds: 5 }); });
  it('拒绝失败、结果未知、越界和错误单位', () => { expect(cpuSamples([execution('error', 40, {}, 'error'), execution('unknown', 40, {}, 'outcome_unknown'), execution('negative', -1), execution('over', 101), execution('unit', 20, { unit: 'ms' }), execution('string', '40'), execution('date', 20, { collected_at: 'invalid' })])).toEqual([]); });
  it('按采集时间排序而非接收顺序', () => { expect(cpuSamples([execution('later', 20, { collected_at: '2026-12-10T11:00:00Z' }), execution('earlier', 10)]).map(s => s.id)).toEqual(['earlier', 'later']); });
  it('修复观察与未知阶段不计入正常趋势，兼容省略阶段的历史结果', () => { const legacy = execution('legacy', 10); const normal = execution('normal', 20); normal.data.execution_phase = 'normal'; const observation = execution('repair', 90); observation.data.execution_phase = 'repair_observation'; const unknown = execution('unknown-phase', 80); unknown.data.execution_phase = 'unrecognized'; expect(cpuSamples([legacy, normal, observation, unknown]).map(s => s.id)).toEqual(['legacy', 'normal']); expect(isNormalExecution(observation)).toBe(false); expect(isNormalExecution(unknown)).toBe(false); });
});
describe('诚实的状态展示', () => {
  it('未知状态不替换成成功', () => { expect(statusText('UNKNOWN_NEW_STATUS')).toBe('UNKNOWN_NEW_STATUS'); expect(statusText(undefined)).toBe('未上报'); expect(statusText('STOP_REQUESTED')).toBe('停止待确认'); });
  it('缺失与错误时间有明确表示', () => { expect(dateText(undefined)).toBe('尚无记录'); expect(dateText('invalid')).toBe('时间不可用'); });
  it('暂停与停止请求不冒充设备确认', () => { const task = { status: 'PAUSED', assignments: [{ status: 'PAUSE_REQUESTED' }] } as Task; expect(taskDisplayState(task)).toBe('PAUSE_REQUESTED'); expect(taskDisplayState({ ...task, status: 'STOPPED', assignments: [{ id: 'a', robot_id: 'r', status: 'STOP_REQUESTED' }] })).toBe('STOP_REQUESTED'); });
  it('全体员工确认后再显示完成控制', () => { const task = { status: 'STOPPED', assignments: [{ status: 'STOPPED' }, { status: 'STOPPED' }] } as Task; expect(taskDisplayState(task)).toBe('STOPPED'); expect(taskDisplayState({ ...task, assignments: [...task.assignments, { id: 'c', robot_id: 'r', status: 'STOP_REQUESTED' }] })).toBe('STOP_REQUESTED'); });
  it('未接收分配不显示实际运行，多员工分别聚合', () => { const task = { status: 'RUNNING', assignments: [{ status: 'PENDING' }] } as Task; expect(taskDisplayState(task)).toBe('WAITING_ROBOT'); expect(taskDisplayState({ ...task, assignments: [...task.assignments, { id: 'b', robot_id: 'r', status: 'RUNNING' }] })).toBe('PARTIAL'); });
});
