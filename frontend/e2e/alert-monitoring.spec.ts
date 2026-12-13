import { expect, test } from '@playwright/test';

test('警告按主机名和监控标题展示，点击查看详情，恢复后自动退出待处理并保留历史', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const alert = { id: 'monitor-alert', robot_id: 'r1', task_id: 't1', task_title: '打印服务监控',
    title: '业务服务停止', reason: 'Spooler 服务已停止', status: 'OPEN', acknowledged: false,
    created_at: '2026-12-12T04:00:00Z', recovery_reason: '' };
  const robots = [{ id: 'r1', name: 'æœ¬æœº', hostname: 'OFFICE-PC', status: 'ONLINE', revoked: false, profile: { alias: 'office-pc' }, capabilities: {} }];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/bootstrap') return route.fulfill({ json: { initialized: true, version: '0.4.1' } });
    if (path === '/api/me') return route.fulfill({ json: { id: 'admin', username: 'tester', role: 'admin' } });
    if (path === '/api/robots') return route.fulfill({ json: robots });
    if (path === '/api/overview') return route.fulfill({ json: { alerts: alert.status === 'OPEN' ? 1 : 0 } });
    if (path === '/api/alerts') return route.fulfill({ json: [alert] });
    if (path === '/api/alerts/monitor-alert') return route.fulfill({ json: { alert, robot: robots[0],
      monitor: { task: { id: 't1', title: '打印服务监控', prompt: '监控 Spooler，停止时上报', status: 'RUNNING', interval_seconds: 60 },
        assignment: { id: 'assignment-1', status: 'RUNNING', desired_state: 'RUNNING' },
        triggers: [{ id: 'trigger-1', definition: { name: '打印服务停止', type: 'service_state', service_name: 'Spooler', target_status: 'stopped' }, desired_state: 'ENABLED', reported_state: 'ENABLED', last_outcome: 'success' }] },
      results: [{ id: 'result-1', received_at: '2026-12-12T04:01:00Z', data: { outcome: 'success', tool_results: [{ tool: 'service.status', data: { service_name: 'Spooler', status: 'Stopped' } }] } }] } });
    if (path === '/api/alerts/monitor-alert/ack') { alert.acknowledged = true; return route.fulfill({ json: alert }); }
    return route.fulfill({ json: [] });
  });
  await page.goto('/#alerts');
  const summary = page.getByRole('button', { name: '查看监控详情 OFFICE-PC 打印服务监控', exact: true });
  await expect(summary).toBeVisible();
  await expect(page.locator('.operations-list')).not.toContainText('æœ¬æœº');
  await expect(page.getByText('Spooler 服务已停止', { exact: true })).toHaveCount(0);
  await summary.click();
  await expect(summary).toHaveAttribute('aria-expanded', 'true');
  await expect(page.getByText('Spooler 服务已停止', { exact: true })).toBeVisible();
  await expect(page.getByText('监控 Spooler，停止时上报', { exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '监控规则', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '最近执行结果', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '确认', exact: true }).click();
  await expect(summary).toBeVisible();
  await expect(page.locator('.operations-list')).toContainText('人工已确认');
  await page.screenshot({ path: '../artifacts/alert-monitoring/details-desktop.png', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.screenshot({ path: '../artifacts/alert-monitoring/details-mobile.png', fullPage: true });
  alert.status = 'RESOLVED'; alert.recovery_reason = '监控确认 Spooler 已恢复运行';
  await expect(summary).toHaveCount(0, { timeout: 10000 });
  await expect(page.getByText('当前没有符合条件的警告', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '已恢复 / 已结束', exact: true }).click();
  await expect(summary).toBeVisible();
  await summary.click();
  await expect(page.getByText('监控确认 Spooler 已恢复运行', { exact: true })).toBeVisible();
  expect(errors).toEqual([]);
});
