import { expect, test } from '@playwright/test';

test('机器人列表慢加载时不会把机器 ID 当作会话，并可直接发送指令', async ({ page }) => {
  const errors: string[] = []; const requests: string[] = []; const writes: unknown[] = [];
  page.on('pageerror', e => errors.push(e.message));
  let release!: () => void;
  const ready = new Promise<void>(resolve => { release = resolve; });
  const robot = { id: 'slow-robot', hostname: 'SLOW-PC', name: '慢加载机器人', status: 'ONLINE', revoked: false, profile: { alias: 'slow' } };
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/robots') { await ready; return route.fulfill({ json: [robot] }); }
    if (path.startsWith('/api/conversations/')) requests.push(path);
    if (path === '/api/chat') { writes.push(route.request().postDataJSON()); return route.fulfill({ json: { conversation_id: 'new-chat', runs: [] } }); }
    return route.fulfill({ json: path === '/api/bootstrap' ? { initialized: true, version: '0.5.0' }
      : path === '/api/me' ? { id: 'tester', username: 'tester', role: 'admin' }
      : path === '/api/overview' ? { model_configured: true }
      : path === '/api/conversations/new-chat' ? { id: 'new-chat', messages: [], runs: [] } : [] });
  });
  await page.goto('/#chat/slow-robot');
  const input = page.getByRole('textbox', { name: '对话消息' });
  await expect(input).toBeVisible();
  expect(requests).toEqual([]);
  release();
  await expect(input).toHaveValue('@slow ');
  await input.fill('@slow 检查 CPU');
  await page.getByRole('button', { name: '发送', exact: true }).click();
  await expect(page).toHaveURL(/#chat\/new-chat$/);
  expect(writes).toHaveLength(1);
  expect(requests).not.toContain('/api/conversations/slow-robot');
  expect(errors).toEqual([]);
});
