import { expect, test } from '@playwright/test';

const robot = { id: 'fixture-pc', name: 'Fixture', hostname: 'FIXTURE-PC', status: 'ONLINE', revoked: false, profile: { alias: 'fixture' } };
const command = { type: 'computer.reboot', task_id: 'fixture-task', operation_id: 'fixture-op', status: 'AWAITING_CONFIGURATION', force_apps_closed: false, auto_login_once: true };
const run = { id: 'fixture-run', robot_id: robot.id, robot_name: robot.hostname, alias: 'fixture', status: 'COMMAND_SUBMITTED', reply: '请配置仅本次自动登录。配置完成前不会重启电脑。', steps: [], command };
const conversation = { id: 'fixture-chat', title: 'Synthetic only', messages: [{ id: 'm', role: 'user', content: '@fixture 重启电脑并进入桌面', run_ids: [run.id] }], runs: [run] };
function fixture(path: string) { return path === '/api/bootstrap' ? { initialized: true, version: '0.4.2' } : path === '/api/me' ? { id: 'test-admin', role: 'admin', username: 'test-admin' } : path === '/api/robots' ? [robot] : path === '/api/overview' ? { model_configured: true } : path === '/api/conversations/fixture-chat' ? conversation : []; }

test('专用密码窗口配置一次登录并明确授权强制关闭应用', async ({ page }) => {
  const configurations: Record<string, unknown>[] = []; const chats: unknown[] = [];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/chat') chats.push(route.request().postDataJSON());
    if (path === '/api/reboots/fixture-op/login') { configurations.push(route.request().postDataJSON()); return route.fulfill({ json: { ...command, status: 'PREPARING' } }); }
    return route.fulfill({ json: fixture(path) });
  });
  await page.goto('/#chat/fixture-chat');
  await page.getByRole('button', { name: '配置本次自动登录', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '仅本次自动登录 · FIXTURE-PC' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel('Windows 登录密码', { exact: true })).toHaveAttribute('type', 'password');
  await dialog.getByLabel('Windows 账号', { exact: true }).fill('test-user');
  await dialog.getByLabel('Windows 登录密码', { exact: true }).fill('SYNTHETIC-PRIVATE-ONLY');
  await dialog.getByRole('checkbox').check();
  await dialog.getByRole('button', { name: '配置并执行本次重启', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  expect(configurations).toEqual([{ username: 'test-user', domain: '.', password: 'SYNTHETIC-PRIVATE-ONLY', force_apps_closed: true }]);
  expect(chats).toHaveLength(0);
  await expect(page.locator('body')).not.toContainText('SYNTHETIC-PRIVATE-ONLY');
});

test('登录策略受阻时展示真实原因且不能下发重启', async ({ page }) => {
  let writes = 0;
  const blocked = { ...conversation, runs: [{ ...run, command: { ...command, auto_login_reason: 'LOGIN_POLICY_BLOCKED: 电脑启用了登录告示' } }] };
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() === 'POST') writes++;
    return route.fulfill({ json: path === '/api/conversations/fixture-chat' ? blocked : fixture(path) });
  });
  await page.goto('/#chat/fixture-chat');
  await page.getByRole('button', { name: '配置本次自动登录', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog).toContainText('电脑启用了登录告示');
  await expect(dialog.getByRole('button', { name: '配置并执行本次重启' })).toBeDisabled();
  expect(writes).toBe(0);
});

test('配置失败立即清空密码且不自动重试', async ({ page }) => {
  let attempts = 0;
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/login')) { attempts++; return route.fulfill({ status: 409, json: { detail: 'Synthetic policy rejection' } }); }
    return route.fulfill({ json: fixture(path) });
  });
  await page.goto('/#chat/fixture-chat');
  await page.getByRole('button', { name: '配置本次自动登录', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Windows 账号', { exact: true }).fill('test-user');
  const password = dialog.getByLabel('Windows 登录密码', { exact: true });
  await password.fill('SYNTHETIC-PRIVATE-ONLY');
  await dialog.getByRole('button', { name: '配置并执行本次重启', exact: true }).click();
  await expect(dialog.getByRole('alert')).toContainText('Synthetic policy rejection');
  await expect(password).toHaveValue('');
  expect(attempts).toBe(1);
});
