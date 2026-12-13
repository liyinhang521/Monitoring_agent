import { expect, test } from '@playwright/test';

test('警告和批复使用独立列表，人工确认与恢复分开，设置位于左下角', async ({ page }) => {
  const robots = [{ id: 'r1', name: 'OFFICE-PC', hostname: 'OFFICE-PC', status: 'ONLINE', revoked: false, profile: { alias: 'office-pc' }, capabilities: {} }];
  const alerts = [{ id: 'a1', title: '业务服务停止', reason: 'Spooler stopped', robot_id: 'r1', status: 'OPEN', acknowledged: false, created_at: '2026-12-12T04:00:00Z' }, { id: 'a2', title: '监控执行异常', reason: 'Monitor failed', robot_id: 'r1', status: 'RESOLVED', recovery_reason: '连续三次验证恢复', acknowledged: false, created_at: '2026-12-12T04:00:00Z' }];
  const approvals = [{ id: 'p1', kind: 'agent_run', title: '对话任务需要处理', reason: 'Need central handling', robot_id: 'r1', status: 'PENDING', action: '按当前授权重新尝试原任务', created_at: '2026-12-12T04:00:00Z' }];
  let decision = '';
  await page.route('**/api/**', async route => {
    const request = route.request(); const path = new URL(request.url()).pathname;
    if (path === '/api/alerts/a1/ack') { alerts[0].acknowledged = true; return route.fulfill({ json: alerts[0] }); }
    if (path === '/api/approvals/p1/decision') { decision = request.postDataJSON().decision; approvals[0].status = 'APPROVED'; return route.fulfill({ json: approvals[0] }); }
    if (path === '/api/bootstrap') return route.fulfill({ json: { initialized: true, version: '0.4.0' } });
    if (path === '/api/me') return route.fulfill({ json: { id: 'admin', username: 'tester', role: 'admin' } });
    if (path === '/api/robots') return route.fulfill({ json: robots });
    if (path === '/api/overview') return route.fulfill({ json: { alerts: 1, pending_approvals: 1, model_configured: true } });
    if (path === '/api/alerts') return route.fulfill({ json: alerts });
    if (path === '/api/approvals') return route.fulfill({ json: approvals });
    if (path === '/api/settings') return route.fulfill({ json: { model_base_url: '', model_name: '', data_retention_days: 30, lease_seconds: 300 } });
    return route.fulfill({ json: [] });
  });
  await page.goto('/#alerts');
  await expect(page.getByRole('heading', { name: '警告', exact: true })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await page.getByRole('button', { name: '确认', exact: true }).click();
  await expect(page.locator('.operations-row')).toContainText('人工已确认');
  await expect(page.locator('.operations-row')).toContainText('发现异常');
  await page.getByRole('button', { name: '已恢复 / 已结束', exact: true }).click();
  await expect(page.locator('.operations-row')).toContainText('已恢复');
  await page.getByRole('button', { name: '查看监控详情 OFFICE-PC 监控执行异常', exact: true }).click();
  await expect(page.locator('.operations-row')).toContainText('连续三次验证恢复');
  await page.screenshot({ path: '../artifacts/console-0.4.0/alerts-desktop.png', fullPage: true });
  await page.getByRole('navigation').getByRole('button', { name: /批复/ }).click();
  await page.getByRole('button', { name: '同意重试', exact: true }).click();
  expect(decision).toBe('approve');
  await page.getByRole('button', { name: '已同意', exact: true }).click();
  await expect(page.locator('.operations-row')).toContainText('已同意');
  await page.screenshot({ path: '../artifacts/console-0.4.0/approvals-desktop.png', fullPage: true });
  await page.getByRole('button', { name: '设置', exact: true }).click();
  await expect(page.getByLabel('SMTP 地址')).toBeVisible();
  await expect(page.getByLabel('收件人')).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
});

test('邮件配置保存收件人和连接参数，空密码保留，失败记录可以人工重试', async ({ page }) => {
  let settings: Record<string, unknown> = { model_base_url: 'http://localhost:9999/v1', model_name: 'existing-model', data_retention_days: 30, lease_seconds: 300 };
  const writes: Record<string, unknown>[] = [];
  const notifications = [{ id: 'mail-failure', subject: '测试异常提醒', status: 'FAILED', attempts: 3, created_at: '2026-12-12T04:00:00Z', error: 'SMTPException' }];
  let retried = false;
  await page.route('**/api/**', async route => {
    const request = route.request(); const path = new URL(request.url()).pathname;
    if (path === '/api/bootstrap') return route.fulfill({ json: { initialized: true, version: '0.4.0' } });
    if (path === '/api/me') return route.fulfill({ json: { id: 'admin', username: 'tester', role: 'admin' } });
    if (path === '/api/overview') return route.fulfill({ json: { model_configured: true } });
    if (path === '/api/settings') {
      if (request.method() === 'PUT') {
        const body = request.postDataJSON(); writes.push(body);
        settings = { ...settings, ...body, smtp_password_configured: true };
        delete settings.smtp_password;
      }
      return route.fulfill({ json: settings });
    }
    if (path === '/api/notifications') return route.fulfill({ json: notifications });
    if (path === '/api/notifications/mail-failure/retry') { retried = true; notifications[0].status = 'PENDING'; return route.fulfill({ json: { status: 'PENDING' } }); }
    return route.fulfill({ json: [] });
  });
  await page.goto('/#settings');
  await page.getByLabel('启用邮件提醒', { exact: true }).check();
  await page.getByLabel('SMTP 地址', { exact: true }).fill('smtp.example.test');
  await page.getByLabel('发件人', { exact: true }).fill('robot@example.test');
  await page.getByLabel('收件人', { exact: true }).fill('leader@example.test\noperator@example.test');
  await page.getByLabel('登录密码', { exact: true }).fill('test-only-password');
  await page.getByRole('button', { name: '保存监控与邮件设置', exact: true }).click();
  await expect(page.getByText('监控与邮件设置已保存。', { exact: true })).toBeVisible();
  expect(writes[0]).toMatchObject({ model_name: 'existing-model', mail_enabled: true, smtp_host: 'smtp.example.test', smtp_port: 587, smtp_security: 'starttls', smtp_password: 'test-only-password', mail_recipients: ['leader@example.test', 'operator@example.test'] });
  await expect(page.getByLabel('登录密码', { exact: true })).toHaveValue('');
  await page.getByRole('button', { name: '保存监控与邮件设置', exact: true }).click();
  await expect.poll(() => writes.length).toBe(2);
  expect(writes[1]).not.toHaveProperty('smtp_password');
  await page.getByRole('button', { name: '重新发送', exact: true }).click();
  await expect(page.getByText('等待发送', { exact: true })).toBeVisible();
  expect(retried).toBe(true);
  await page.screenshot({ path: '../artifacts/console-0.4.0/mail-settings-desktop.png', fullPage: true });
});
