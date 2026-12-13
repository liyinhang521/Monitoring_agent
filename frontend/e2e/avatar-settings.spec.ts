import { expect, test } from '@playwright/test';

test('左下角头像进入设置，退出登录保持独立', async ({ page }) => {
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    const json = path === '/api/bootstrap' ? { initialized: true, version: '0.5.0' }
      : path === '/api/me' ? { id: 'fixture-admin', username: 'tester', role: 'admin' }
      : path === '/api/overview' ? { model_configured: true }
      : path === '/api/settings' ? { model_base_url: '', model_name: '', model_configured: false, lease_seconds: 30, data_retention_days: 30 }
      : [];
    return route.fulfill({ json });
  });
  await page.goto('/');
  const settings = page.getByRole('button', { name: '设置', exact: true });
  await expect(settings.locator('.user-avatar')).toHaveCount(1);
  await expect(page.locator('.settings-gear')).toHaveCount(0);
  expect((await settings.boundingBox())!.y).toBeGreaterThan(400);
  await settings.click();
  await expect(page.getByRole('heading', { name: '平台设置' })).toBeVisible();
  await expect(page.getByRole('button', { name: '退出登录', exact: true })).toBeVisible();
  await page.screenshot({ path: '../artifacts/platform-0.5.0/avatar-settings.png', fullPage: true });
});
