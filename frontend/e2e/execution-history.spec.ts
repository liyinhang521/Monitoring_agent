import { expect, test } from '@playwright/test';

test('无模型时可从任务页下发采集模板，从机器人查看和暂停已登记规则', async ({ page }) => {
  const robot = { id: 'r', name: '工作机', hostname: 'test-pc', group_name: 'test', profile: { alias: 'pc' }, status: 'ONLINE' };
  const task = { id: 'task', title: '定时采样', prompt: '检查 CPU', robot_ids: ['r'], status: 'RUNNING', plan_mode: 'template', assignments: [], created_by: 'admin' };
  const rule = { id: 'rule', robot_id: 'r', task_id: 'task', revision: 1, control_seq: 1, desired_state: 'ENABLED', reported_state: 'ENABLED', definition: { type: 'interval', name: '定时规则', script: { steps: [] } } };
  let created = false, stopped = false;
  await page.route('**/api/**', route => {
    const req = route.request(), p = new URL(req.url()).pathname;
    let data: unknown = [];
    if (p === '/api/bootstrap') data = { initialized: true, version: 'test' };
    if (p === '/api/me') data = { id: 'admin', username: 'admin', role: 'admin' };
    if (p === '/api/overview') data = { model_configured: false };
    if (p === '/api/robots') data = [robot];
    if (p === '/api/tasks') {
      if (req.method() === 'POST') {
        expect(req.postDataJSON()).toMatchObject({ plan_mode:'template', template:'cpu', allowed_tools:['cpu.sample'], robot_ids:['r'] });
        created = true; data = task;
      } else data = created ? [task] : [];
    }
    if (p === '/api/triggers') data = created ? [rule] : [];
    if (p === '/api/triggers/rule/control') {
      expect(req.postDataJSON().action).toBe('pause'); rule.desired_state = 'PAUSED'; stopped = true; data = rule;
    }
    return route.fulfill({ json: data });
  });
  await page.goto('/#tasks');
  await page.getByRole('button', { name: '创建任务', exact: true }).click();
  await page.getByLabel('卡片名称').fill(task.title);
  await page.getByLabel('原始业务提示词').fill(task.prompt);
  await page.getByRole('checkbox', { name: /工作机/ }).check();
  await page.getByRole('button', { name: '创建并分配卡片' }).click();
  await expect(page).toHaveURL(/#tasks\/task$/);
  await page.goto('/#robots/r');
  await page.getByRole('button', { name: '详情', exact: true }).click();
  await expect(page.getByRole('heading', { name: '定时规则', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '暂停', exact: true }).click();
  await expect(page.getByRole('button', { name: '恢复', exact: true })).toBeVisible();
  expect(stopped).toBeTruthy();
});

test('任务按机器分开展示；历史按需分页、追踪，并可调整保留期限', async ({ page }) => {
  let days = 30, detailReads = 0;
  const previews: string[] = [];
  const robots = ['alpha', 'beta'].map(id => ({ id, name: id, hostname: id, status: 'ONLINE', profile: { alias: id } }));
  const task = { id: 'shared', title: '双机采样', prompt: '获取 CPU', robot_ids: ['alpha', 'beta'], status: 'RUNNING', plan_mode: 'model', assignments: [] };
  const item = { key: 'results:r', title: task.title, robot: 'beta', type: 'execution_result', status: 'success', time: '2026-12-12T12:00:00Z', task_id: task.id, occurrence_id: 'occ1' };
  await page.route('**/api/**', async route => {
    const req = route.request(), url = new URL(req.url()), p = url.pathname;
    let data: unknown = [];
    if (p === '/api/bootstrap') data = { initialized: true, version: 'test' };
    if (p === '/api/me') data = { id: 'test', username: 'test', role: 'admin' };
    if (p === '/api/robots') data = robots;
    if (p === '/api/tasks') data = [task];
    if (p === '/api/overview') data = { model_configured: false };
    if (p === '/api/tasks/shared/results') {
      const robot = url.searchParams.get('robot_id')!;
      previews.push(robot); expect(url.searchParams.get('limit')).toBe('5');
      data = [{ id: 'r', robot_id: robot, data: { outcome: 'success', summary: `${robot} 的结果` } }];
    }
    if (p === '/api/history') {
      expect(url.searchParams.get('task_id')).toBe(task.id);
      expect(url.searchParams.get('robot_id')).toBe('beta');
      const previous = url.searchParams.has('before'), tracing = url.searchParams.has('occurrence_id');
      data = { items: [{ ...item, title: previous ? '较早的采样' : tracing ? '本次执行事件' : task.title }], next_cursor: previous || tracing ? null : 15, retention_days: days };
    }
    if (p.startsWith('/api/history/')) { detailReads++; data = { ...item, detail: { occurrence_id: 'occ1', execution_id: 'trace-only' } }; }
    if (p === '/api/settings') {
      if (req.method() === 'PUT') days = req.postDataJSON().data_retention_days;
      data = { model_base_url: '', model_name: '', data_retention_days: days, lease_seconds: 300 };
    }
    return route.fulfill({ json: data });
  });
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto('/#tasks');
  const beta = page.locator('.machine-task-group').filter({ has: page.getByRole('heading', { name: 'beta', exact: true }) });
  await beta.getByRole('button', { name: '查看 双机采样', exact: true }).click();
  await expect(beta).toContainText('beta 的结果');
  expect(previews).not.toContain('alpha');
  await beta.getByRole('link', { name: '查看完整历史' }).click();
  await expect(page.getByRole('heading', { name: '执行历史' })).toBeVisible();
  await page.getByRole('button', { name: '下一页' }).click();
  await expect(page.getByRole('button', { name: /较早的采样/ })).toBeVisible();
  await page.getByRole('button', { name: '上一页' }).click();
  expect(detailReads).toBe(0);
  await page.getByRole('button', { name: /双机采样/ }).click();
  await page.getByText('查看追踪日志').click();
  await expect(page.getByRole('dialog')).toContainText('trace-only');
  await page.getByRole('button', { name: '查看同一次执行的事件' }).click();
  await expect(page.getByRole('button', { name: /本次执行事件/ })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.goto('/#settings');
  await page.getByLabel('任务执行历史保留天数').fill('7');
  await page.getByRole('button', { name: '保存平台设置', exact: true }).click();
  await expect(page.getByText('连接配置与平台策略已保存到中台。')).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('任务执行历史保留天数')).toHaveValue('7');
});
