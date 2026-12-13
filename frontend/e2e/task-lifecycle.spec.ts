import { expect, test, type Page } from '@playwright/test';

async function mockTasks(page: Page, role = 'admin') {
  const state = {
    failDelete: false,
    calls: [] as { id: string; action: string }[],
    tasks: [
      { id: 'active', title: 'CPU 监控', prompt: '监控 CPU', robot_ids: ['r1', 'r2'], status: 'RUNNING', plan_mode: 'model', interval_seconds: 60, created_by: 'tester', assignments: [] },
      { id: 'paused', title: '暂停的任务', prompt: '监控进程', robot_ids: ['r1'], status: 'PAUSED', plan_mode: 'template', interval_seconds: 60, created_by: 'tester', assignments: [] },
      { id: 'command', title: '单次重启', prompt: '重启一次', robot_ids: ['r1'], status: 'COMPLETED', plan_mode: 'command', interval_seconds: 0, created_by: 'tester', assignments: [] },
    ],
  };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/bootstrap') return route.fulfill({ json: { initialized: true, version: '0.4.2' } });
    if (path === '/api/me') return route.fulfill({ json: { id: 'tester', username: 'tester', role } });
    if (path === '/api/overview') return route.fulfill({ json: { model_configured: true } });
    if (path === '/api/robots') return route.fulfill({ json: ['r1', 'r2'].map(id => ({ id, hostname: id, name: id, status: 'ONLINE', revoked: false, profile: { alias: id } })) });
    if (path === '/api/tasks') return route.fulfill({ json: state.tasks });
    const match = path.match(/^\/api\/tasks\/([^/]+)\/(control|delete)$/);
    if (match) {
      const task = state.tasks.find(task => task.id === match[1])!;
      const action = match[2] === 'delete' ? 'delete' : route.request().postDataJSON().action;
      state.calls.push({ id: task.id, action });
      if (action === 'delete') {
        if (state.failDelete) return route.fulfill({ status: 503, json: { detail: '删除暂时失败' } });
        state.tasks = state.tasks.filter(row => row.id !== task.id);
        return route.fulfill({ json: { ok: true } });
      }
      task.status = action === 'stop' ? 'STOPPED' : action === 'pause' ? 'PAUSED' : 'RUNNING';
      return route.fulfill({ json: task });
    }
    return route.fulfill({ json: [] });
  });
  return state;
}

test('持续任务停止后可以启动，删除确认移除所有机器人下的同一任务', async ({ page }) => {
  const state = await mockTasks(page);
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto('/#tasks');
  const machine = page.locator('.machine-task-group').first();
  await machine.getByRole('button', { name: '停止 CPU 监控', exact: true }).click();
  await expect(machine.getByRole('button', { name: '启动 CPU 监控', exact: true })).toBeVisible();
  await machine.getByRole('button', { name: '启动 CPU 监控', exact: true }).click();
  await expect(machine.getByRole('button', { name: '停止 CPU 监控', exact: true })).toBeVisible();
  await machine.getByRole('button', { name: '启动 暂停的任务', exact: true }).click();
  await expect(machine.getByRole('button', { name: '暂停 暂停的任务', exact: true })).toBeVisible();
  await machine.getByRole('button', { name: '删除 CPU 监控', exact: true }).click();
  let dialog = page.getByRole('dialog', { name: '删除任务', exact: true });
  await expect(dialog).toContainText('执行历史和操作证据保留');
  await dialog.getByRole('button', { name: '取消', exact: true }).click();
  expect(state.calls.filter(call => call.action === 'delete')).toHaveLength(0);
  await expect(page.getByRole('button', { name: '删除 CPU 监控', exact: true })).toHaveCount(2);
  await machine.getByRole('button', { name: '删除 CPU 监控', exact: true }).click();
  dialog = page.getByRole('dialog', { name: '删除任务', exact: true });
  state.failDelete = true;
  await dialog.getByRole('button', { name: '确认删除', exact: true }).click();
  await expect(dialog).toContainText('删除暂时失败');
  expect(state.tasks.some(task => task.id === 'active')).toBeTruthy();
  state.failDelete = false;
  await dialog.getByRole('button', { name: '确认删除', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole('button', { name: '删除 CPU 监控', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '启动 单次重启', exact: true })).toHaveCount(0);
  expect(state.calls.slice(0, 3)).toEqual([{ id: 'active', action: 'stop' }, { id: 'active', action: 'start' }, { id: 'paused', action: 'start' }]);
  await page.reload();
  await expect(page.getByRole('button', { name: '删除 CPU 监控', exact: true })).toHaveCount(0);
  expect(errors).toEqual([]);
});

test('查看者没有任务控制或删除入口', async ({ page }) => {
  await mockTasks(page, 'viewer');
  await page.goto('/#tasks');
  await expect(page.locator('.machine-task-group')).toHaveCount(2);
  await expect(page.getByRole('button', { name: /^(停止|启动|暂停|删除) / })).toHaveCount(0);
});

test('窄屏停止、启动和删除入口可用，页面无水平溢出', async ({ page }) => {
  await mockTasks(page);
  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto('/#tasks');
  const machine = page.locator('.machine-task-group').first();
  await machine.getByRole('button', { name: '停止 CPU 监控', exact: true }).click();
  await expect(machine.getByRole('button', { name: '启动 CPU 监控', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.screenshot({ path: '../artifacts/task-lifecycle/mobile.png', fullPage: true });
  await machine.getByRole('button', { name: '删除 CPU 监控', exact: true }).click();
  await expect(page.getByRole('dialog', { name: '删除任务', exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});
