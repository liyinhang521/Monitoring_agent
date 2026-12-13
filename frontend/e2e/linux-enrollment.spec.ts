import { expect, test } from '@playwright/test';
test('Linux 注册提供 systemd 安装命令且不将密钥写入命令行', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    return route.fulfill({ json: path === '/api/bootstrap' ? { initialized: true, version: '0.5.0' }
      : path === '/api/me' ? { id: 'fixture', username: 'tester', role: 'admin' }
      : path === '/api/overview' ? { model_configured: true }
      : path === '/api/enrollment-tokens' ? { token: 'SYNTHETIC-LINUX-KEY', expires_at: '2026-12-12T23:00:00+08:00' } : [] });
  });
  await page.goto('/#robots');
  await page.getByRole('button', { name: '密钥配置', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '机器人密钥配置' });
  await dialog.getByRole('combobox', { name: '机器人系统' }).selectOption('linux');
  await dialog.getByRole('textbox', { name: '中台地址', exact: true }).fill('https://central.example');
  await dialog.getByRole('button', { name: '生成一次性密钥' }).click();
  await expect(dialog).toContainText('0600');
  await expect(dialog.locator('.enrollment-config')).toContainText('--enrollment-token-file /root/robot-enrollment.txt');
  await expect(dialog.locator('.enrollment-config')).not.toContainText('SYNTHETIC-LINUX-KEY');
  await expect(dialog.getByRole('button', { name: '复制接入配置' })).toHaveCount(0);
  await dialog.getByRole('button', { name: '复制安装命令' }).click();
  const command = await page.evaluate(() => navigator.clipboard.readText());
  expect(command).toContain("--central-url 'https://central.example'");
  expect(command).not.toContain('SYNTHETIC-LINUX-KEY');
});
