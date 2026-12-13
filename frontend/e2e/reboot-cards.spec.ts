import { expect, test } from '@playwright/test';

const robot = { id: 'fixture-robot', name: 'Fixture PC', hostname: 'FIXTURE-PC', status: 'ONLINE', revoked: false, profile: { alias: 'fixture' }, capabilities: { reboot_force_supported: true } };
const task = { id: 'fixture-command', title: '单次重启记录', prompt: 'Synthetic command only', plan_mode: 'command', template: 'reboot', robot_ids: [robot.id], allowed_tools: ['computer.reboot'], status: 'RUNNING', assignments: [] };
const command = { type: 'computer.reboot', task_id: task.id, operation_id: 'fixture-op', status: 'PREPARING', force_apps_closed: true };
const run = { id: 'fixture-run', robot_id: robot.id, robot_name: robot.name, alias: 'fixture', status: 'COMMAND_SUBMITTED', reply: '重启请求已提交，等待新开机证据。', steps: [], command };
const conversation = { id: 'fixture-chat', title: 'Synthetic', messages: [{ id: 'message', role: 'user', content: '@fixture 请强制重启电脑一次', run_ids: [run.id] }], runs: [run] };
const fixture = (path: string) => path === '/api/bootstrap' ? { initialized: true, version: '0.4.0' } : path === '/api/me' ? { id: 'test-admin', username: 'test-admin', role: 'admin' } : path === '/api/robots' ? [robot] : path === '/api/tasks' ? [task] : path === '/api/overview' ? { model_configured: true } : [];

test('单次指令以平铺任务记录显示最近五条，保持后端完整历史', async ({ page }) => {
  const results = Array.from({ length: 7 }, (_, i) => ({ id: `record-${i + 1}`, robot_id: robot.id, task_id: task.id, received_at: `2026-12-11T00:00:0${i + 1}Z`, data: { outcome: 'error', error: `fixture-error-${i + 1}`, tool_results: [] } }));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill({ json: path === `/api/tasks/${task.id}/results` ? results : fixture(path) });
  });
  await page.goto(`/#tasks/${task.id}`);
  await expect(page.locator('.persistent-result')).toHaveCount(5);
  await expect(page.locator('.persistent-result').first()).toContainText('fixture-error-7');
  await expect(page.locator('.persistent-result').last()).toContainText('fixture-error-3');
  await expect(page.getByRole('button', { name: `暂停 ${task.title}`, exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: `继续 ${task.title}`, exact: true })).toHaveCount(0);
  expect(results).toHaveLength(7);
});

test('聊天重启回执链接到唯一任务记录，不表示重启已经完成', async ({ page }) => {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill({ json: path === '/api/chat' ? { conversation_id: conversation.id, runs: [run] } : path === `/api/conversations/${conversation.id}` ? conversation : fixture(path) });
  });
  await page.goto(`/#chat/${robot.id}`);
  await page.getByRole('textbox', { name: '对话消息' }).fill('@fixture 请强制重启电脑一次');
  await page.getByRole('button', { name: '发送', exact: true }).click();
  await expect(page.locator('.agent-reply')).toContainText('等待新开机证据');
  await expect(page.getByRole('button', { name: '查看任务记录', exact: true })).toHaveCount(1);
  await page.getByRole('button', { name: '查看任务记录', exact: true }).click();
  await expect(page.getByRole('button', { name: `${task.title} ${task.prompt}`, exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '最近执行结果', exact: true })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('显式强制重启指令在网络失败后保持同一请求标识，成功后不重复提交', async ({ page }) => {
  const requests: { message: string; request_id: string; agent_mode: boolean }[] = [];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/chat') {
      requests.push(route.request().postDataJSON());
      if (requests.length === 1) return route.fulfill({ status: 503, json: { detail: 'Synthetic transport failure' } });
      return route.fulfill({ json: { conversation_id: conversation.id, runs: [run] } });
    }
    return route.fulfill({ json: path === `/api/conversations/${conversation.id}` ? conversation : fixture(path) });
  });
  await page.goto('/#chat');
  await page.getByRole('textbox', { name: '对话消息' }).fill('@fixture 请强制重启电脑一次');
  await page.getByRole('button', { name: '发送', exact: true }).click();
  await expect(page.getByText('Synthetic transport failure')).toBeVisible();
  await page.getByRole('button', { name: '发送', exact: true }).click();
  await expect(page.getByRole('button', { name: '查看任务记录', exact: true })).toBeVisible();
  expect(requests).toHaveLength(2);
  expect(requests[0].message).toBe('@fixture 请强制重启电脑一次');
  expect(requests[0].agent_mode).toBe(true);
  expect(requests[0].request_id).toBeTruthy();
  expect(requests[1].request_id).toBe(requests[0].request_id);
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeDisabled();
});
