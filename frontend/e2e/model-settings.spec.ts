import { expect, test } from '@playwright/test';

// Synthetic API boundary only. No live account, credential, or model request.
test('model test saves current fields first and never tests an old configuration after save fails', async ({ page }) => {
  const initial = { model_base_url: '', model_name: '', model_configured: false, data_retention_days: 30, lease_seconds: 300 };
  let stored = { ...initial };
  let rejectSave = false;
  const calls: string[] = [];
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/bootstrap') return route.fulfill({ json: { initialized: true, version: '0.1.0', model_configured: false } });
    if (path === '/api/me') return route.fulfill({ json: { id: 'test-admin', username: 'test-admin', role: 'admin', groups: [] } });
    if (path === '/api/settings' && route.request().method() === 'PUT') {
      calls.push('save');
      if (rejectSave) return route.fulfill({ status: 400, json: { detail: 'Unapproved host' } });
      const body = route.request().postDataJSON();
      expect(body.model_api_key).toBe('synthetic-key');
      stored = { ...body, model_configured: true };
      delete (stored as Record<string, unknown>).model_api_key;
      return route.fulfill({ json: stored });
    }
    if (path === '/api/settings') return route.fulfill({ json: stored });
    if (path === '/api/settings/test-model') {
      calls.push('test');
      expect(stored.model_name).toBe('gpt-6.1-sol');
      expect(stored.model_base_url).toBe('https://d2go.api.siemens.com.cn:443/v1');
      return route.fulfill({ json: { ok: true, detail: 'Synthetic connection verified' } });
    }
    if (path === '/api/overview') return route.fulfill({ json: { model_configured: false } });
    return route.fulfill({ json: [] });
  });
  await page.goto('/#settings');
  await page.getByLabel('模型 API 基础地址').fill('https://d2go.api.siemens.com.cn:443/v1');
  await page.getByLabel('模型名称', { exact: true }).fill('gpt-6.1-sol');
  await page.getByLabel('API 密钥', { exact: true }).fill('synthetic-key');
  // Accept the previous label so the failing test exposes missing persistence, not a selector change.
  await page.getByRole('button', { name: /保存并测试连接|测试已保存连接/ }).click();
  await expect(page.getByText('Synthetic connection verified')).toBeVisible();
  expect(calls).toEqual(['save', 'test']);
  await expect(page.getByLabel('API 密钥', { exact: true })).toHaveValue('');
  rejectSave = true;
  await page.getByLabel('API 密钥', { exact: true }).fill('synthetic-key');
  await page.getByRole('button', { name: /保存并测试连接|测试已保存连接/ }).click();
  await expect(page.getByRole('alert')).toContainText('Unapproved host');
  expect(calls).toEqual(['save', 'test', 'save']);
  await expect(page.getByLabel('API 密钥', { exact: true })).toHaveValue('synthetic-key');
});
