import { expect, test, type Page } from '@playwright/test';

async function mockPlatform(page: Page, role = 'admin') {
  const state = {
    failed: false,
    renameFailed: false,
    renames: [] as unknown[],
    enrollments: [] as unknown[],
    robots: [
      { id: 'r1', name: '办公机器人', hostname: 'OFFICE-PC', group_name: 'office', status: 'ONLINE', revoked: false, profile: { alias: 'office' }, capabilities: {}, os_version: 'Windows 11', agent_version: '0.4.2', last_seen: '2026-12-12T06:00:00Z' },
      { id: 'r2', name: '实验机器人', hostname: 'LAB-PC', group_name: 'lab', status: 'OFFLINE', revoked: false, profile: { alias: 'lab' }, capabilities: {}, os_version: 'Windows 11', agent_version: '0.4.2', last_seen: '2026-12-12T05:00:00Z' },
      { id: 'r3', name: '旧机器人', hostname: 'OLD-PC', group_name: 'office', status: 'REVOKED', revoked: true, profile: { alias: 'old' }, capabilities: {}, os_version: 'Windows 10', agent_version: '0.4.1' },
    ],
  };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/bootstrap') return route.fulfill({ json: { initialized: true, version: '0.4.2' } });
    if (path === '/api/me') return route.fulfill({ json: { id: 'tester', username: 'tester', role } });
    if (path === '/api/overview') return route.fulfill({ json: { model_configured: true } });
    if (path === '/api/robots') return state.failed ? route.fulfill({ status: 503, json: { detail: '机器人连接查询失败' } }) : route.fulfill({ json: state.robots });
    const rename = path.match(/^\/api\/robots\/([^/]+)\/name$/);
    if (rename) {
      const body = route.request().postDataJSON();
      state.renames.push(body);
      if (state.renameFailed) return route.fulfill({ status: 503, json: { detail: '重命名暂时失败' } });
      const robot = state.robots.find(r => r.id === rename[1])!;
      robot.name = body.name;
      return route.fulfill({ json: robot });
    }
    if (path === '/api/enrollment-tokens') {
      state.enrollments.push(route.request().postDataJSON());
      return route.fulfill({ json: { token: 'TEST-ONLY-ONE-TIME-KEY', expires_at: '2026-12-12T08:00:00Z' } });
    }
    return route.fulfill({ json: [] });
  });
  return state;
}

test('左栏机器人入口列出全部状态，支持搜索筛选、状态刷新和直接访问', async ({ page }) => {
  const state = await mockPlatform(page);
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto('/');
  await page.getByRole('navigation').getByRole('button', { name: '机器人', exact: true }).click();
  await expect(page.getByRole('heading', { name: '机器人管理', exact: true })).toBeVisible();
  await expect(page.locator('tbody tr')).toHaveCount(3);
  await expect(page.locator('tbody tr').nth(0)).toContainText('在线');
  await expect(page.locator('tbody tr').nth(1)).toContainText('掉线');
  await expect(page.locator('tbody tr').nth(2)).toContainText('已撤销');
  await page.getByRole('combobox', { name: '机器人状态筛选' }).selectOption('offline');
  await expect(page.locator('tbody tr')).toHaveCount(1);
  await expect(page.locator('tbody tr')).toContainText('LAB-PC');
  await page.getByRole('combobox', { name: '机器人状态筛选' }).selectOption('all');
  await page.getByRole('textbox', { name: '搜索机器人' }).fill('lab');
  await expect(page.locator('tbody tr')).toHaveCount(1);
  await page.getByRole('textbox', { name: '搜索机器人' }).fill('missing');
  await expect(page.getByText('没有符合条件的机器人', { exact: true })).toBeVisible();
  await page.getByRole('textbox', { name: '搜索机器人' }).fill('');
  state.robots[1].status = 'ONLINE';
  await expect(page.locator('tbody tr').nth(1)).toContainText('在线');
  await page.screenshot({ path: '../artifacts/robot-directory/desktop.png', fullPage: true });
  await page.locator('tbody tr').first().getByRole('button', { name: '查看详情' }).click();
  await expect(page.getByRole('heading', { name: '办公机器人', exact: true }).first()).toBeVisible();
  await expect(page).toHaveURL(/#robots\/r1$/);
  await page.reload();
  await expect(page.getByRole('button', { name: '返回机器人列表' })).toBeVisible();
  await page.getByRole('button', { name: '返回机器人列表' }).click();
  await expect(page.locator('tbody tr')).toHaveCount(3);
  state.failed = true;
  await page.getByRole('button', { name: '刷新', exact: true }).click();
  await expect(page.getByText('机器人连接查询失败', { exact: true })).toBeVisible();
  await expect(page.getByText('数据连接异常 · 显示最后快照', { exact: true })).toBeVisible();
  await expect(page.locator('tbody tr')).toHaveCount(3);
  expect(errors).toEqual([]);
});

test('管理员生成密钥并复制实际安装器接受的接入配置，关闭后不保留密钥', async ({ page, context }) => {
  const state = await mockPlatform(page);
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.goto('/#robots');
  await page.getByRole('button', { name: '密钥配置', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '机器人密钥配置' });
  await dialog.getByRole('textbox', { name: '中台地址', exact: true }).fill('http://office.example');
  await expect(dialog.getByRole('button', { name: '生成一次性密钥' })).toBeDisabled();
  await dialog.getByRole('textbox', { name: '中台地址', exact: true }).fill('https://agents.company.example/api');
  await expect(dialog.getByRole('button', { name: '生成一次性密钥' })).toBeDisabled();
  expect(state.enrollments).toHaveLength(0);
  await dialog.getByRole('textbox', { name: '中台地址', exact: true }).fill('https://agents.company.example');
  await dialog.getByRole('textbox', { name: '机器人名称（可选）', exact: true }).fill('Office-PC-001');
  await dialog.getByRole('textbox', { name: '设备组', exact: true }).fill('office');
  await dialog.getByRole('button', { name: '生成一次性密钥' }).click();
  await expect(dialog.getByText('TEST-ONLY-ONE-TIME-KEY', { exact: true })).toBeVisible();
  expect(state.enrollments).toEqual([{ group_name: 'office' }]);
  await expect(dialog.getByRole('textbox', { name: '设备组', exact: true })).toBeDisabled();
  await dialog.getByRole('button', { name: '复制接入配置' }).click();
  expect(JSON.parse(await page.evaluate(() => navigator.clipboard.readText()))).toEqual({ CentralUrl: 'https://agents.company.example', EnrollmentToken: 'TEST-ONLY-ONE-TIME-KEY', Name: 'Office-PC-001' });
  await dialog.getByRole('button', { name: '复制密钥', exact: true }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('TEST-ONLY-ONE-TIME-KEY');
  await page.screenshot({ path: '../artifacts/robot-directory/key-config.png', fullPage: true });
  await page.keyboard.press('Escape');
  await expect(dialog).toHaveCount(0);
  await page.getByRole('button', { name: '密钥配置', exact: true }).click();
  await expect(page.getByText('TEST-ONLY-ONE-TIME-KEY', { exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: '生成一次性密钥' })).toBeVisible();
});

test('查看者可查看机器人，不能生成密钥；空列表有接入说明', async ({ page }) => {
  const state = await mockPlatform(page, 'viewer');
  await page.goto('/#robots');
  await expect(page.locator('tbody tr')).toHaveCount(3);
  await expect(page.getByRole('button', { name: '密钥配置', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /^重命名/ })).toHaveCount(0);
  state.robots.length = 0;
  await page.getByRole('button', { name: '刷新', exact: true }).click();
  await expect(page.getByText('还没有机器人接入', { exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: '生成注册密钥' })).toHaveCount(0);
});

test('窄屏可以从导航进入列表并配置密钥，页面无水平溢出', async ({ page }) => {
  await mockPlatform(page);
  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto('/');
  await page.getByRole('button', { name: '打开导航' }).click();
  await page.getByRole('navigation').getByRole('button', { name: '机器人', exact: true }).click();
  await expect(page.locator('tbody tr')).toHaveCount(3);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.getByRole('button', { name: '重命名 办公机器人', exact: true }).click();
  await page.getByRole('textbox', { name: '机器人名称', exact: true }).fill('手机助手');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.getByRole('button', { name: '保存名称', exact: true }).click();
  await expect(page.locator('tbody tr').first()).toContainText('手机助手');
  await page.getByRole('button', { name: '密钥配置', exact: true }).click();
  await page.getByRole('button', { name: '生成一次性密钥' }).click();
  await expect(page.getByText('TEST-ONLY-ONE-TIME-KEY', { exact: true })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy();
  await page.screenshot({ path: '../artifacts/robot-directory/mobile-config.png', fullPage: true });
});

test('重命名校验、取消、错误重试和详情入口；任务与聊天同步显示新名称', async ({ page }) => {
  const state = await mockPlatform(page);
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  await page.goto('/#robots');
  await page.getByRole('button', { name: '重命名 办公机器人', exact: true }).click();
  let dialog = page.getByRole('dialog', { name: '重命名机器人', exact: true });
  await expect(dialog.getByRole('button', { name: '保存名称' })).toBeDisabled();
  await dialog.getByRole('textbox', { name: '机器人名称', exact: true }).fill('   ');
  await expect(dialog.getByRole('button', { name: '保存名称' })).toBeDisabled();
  await dialog.getByRole('textbox', { name: '机器人名称', exact: true }).fill('取消的名称');
  await dialog.getByRole('button', { name: '取消', exact: true }).click();
  expect(state.renames).toEqual([]);
  await expect(page.locator('tbody tr').first()).toContainText('办公机器人');
  await page.getByRole('button', { name: '重命名 办公机器人', exact: true }).click();
  dialog = page.getByRole('dialog', { name: '重命名机器人', exact: true });
  await dialog.getByRole('textbox', { name: '机器人名称', exact: true }).fill('  运维助手  ');
  state.renameFailed = true;
  await dialog.getByRole('button', { name: '保存名称' }).click();
  await expect(dialog.getByText('重命名暂时失败', { exact: true })).toBeVisible();
  await expect(page.locator('tbody tr').first()).toContainText('办公机器人');
  state.renameFailed = false;
  await dialog.getByRole('button', { name: '保存名称' }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.locator('tbody tr').first()).toContainText('运维助手');
  await expect(page.locator('tbody tr').first()).toContainText('OFFICE-PC');
  await expect(page.locator('tbody tr').first()).toContainText('@office');
  expect(state.renames).toEqual([{ name: '运维助手' }, { name: '运维助手' }]);
  await page.reload();
  await expect(page.locator('tbody tr').first()).toContainText('运维助手');
  await page.locator('tbody tr').first().getByRole('button', { name: '查看详情' }).click();
  await page.getByRole('button', { name: '重命名', exact: true }).click();
  dialog = page.getByRole('dialog', { name: '重命名机器人', exact: true });
  await expect(dialog.getByRole('textbox', { name: '机器人名称', exact: true })).toHaveValue('运维助手');
  await page.screenshot({ path: '../artifacts/robot-directory/rename.png', fullPage: true });
  await page.keyboard.press('Escape');
  await page.getByRole('navigation').getByRole('button', { name: '任务', exact: true }).click();
  await expect(page.locator('.machine-task-group').first()).toContainText('运维助手');
  await page.getByRole('navigation').getByRole('button', { name: '新聊天', exact: true }).click();
  await page.getByRole('textbox', { name: '对话消息' }).fill('@');
  await expect(page.getByRole('option').filter({ hasText: 'office' }).first()).toContainText('运维助手');
  expect(errors).toEqual([]);
});
