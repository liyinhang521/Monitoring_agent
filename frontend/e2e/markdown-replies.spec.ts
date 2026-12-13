import { expect, test, type Page } from '@playwright/test';

async function showReply(page: Page, reply: string, history?: string) {
  const robot = { id: 'markdown-pc', hostname: 'DINM5CG3153SJJ', name: 'Robot', status: 'ONLINE', revoked: false, profile: { alias: 'dinm5cg3153sjj' } };
  const run = { id: 'markdown-run', robot_id: robot.id, robot_name: robot.hostname, status: 'COMPLETED', reply, steps: [] };
  const conversation = { id: 'markdown-chat', title: 'Markdown fixture', runs: [run], messages: [
    { id: 'user', role: 'user', content: '@dinm5cg3153sjj **原样输入**', run_ids: [run.id] },
    ...(history ? [{ id: 'history', role: 'assistant', robot_name: robot.hostname, content: history }] : []),
  ] };
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    const json = path === '/api/bootstrap' ? { initialized: true, version: '0.4.2' }
      : path === '/api/me' ? { id: 'fixture-admin', username: 'tester', role: 'admin' }
      : path === '/api/overview' ? { model_configured: true }
      : path === '/api/robots' ? [robot]
      : path === '/api/conversations/markdown-chat' ? conversation : [];
    return route.fulfill({ json });
  });
  await page.goto('/#chat/markdown-chat');
}

test('机器人回复渲染 Markdown，历史恢复消息也保持格式', async ({ page }) => {
  const reply = ['## 重启状态', '**尚未执行重启**', '', '- 请求已登记', '- 电脑启用了登录告示', '',
    '1. 请电脑管理员确认登录策略', '2. 通过专用窗口配置本次登录', '', '~~~powershell', 'Get-Service', '~~~', '',
    '| 检查项 | 结果 |', '| --- | --- |', '| 桌面 | 未核验 |'].join('\n');
  await showReply(page, reply, '**监控已恢复**\n\n- 连续三次检查成功');
  const answer = page.locator('.agent-reply');
  await expect(answer.getByRole('heading', { name: '重启状态' })).toBeVisible();
  await expect(answer.locator('strong').filter({ hasText: '尚未执行重启' })).toBeVisible();
  await expect(answer.locator('ul > li')).toHaveCount(2);
  await expect(answer.locator('ol > li')).toHaveCount(2);
  await expect(answer.locator('pre code')).toHaveText('Get-Service\n');
  await expect(answer.getByRole('cell', { name: '未核验' })).toBeVisible();
  await expect(page.locator('.workspace-message.assistant strong').filter({ hasText: '监控已恢复' })).toBeVisible();
  await expect(page.locator('.workspace-message.user')).toContainText('**原样输入**');
  await page.screenshot({ path: '../artifacts/markdown-replies/desktop.png', fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBeTruthy();
  await page.screenshot({ path: '../artifacts/markdown-replies/mobile.png', fullPage: true });
});

test('Markdown 回复不会执行 HTML 或危险链接', async ({ page }) => {
  const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
  await showReply(page, '<script>window.markdownInjected=true</script>\n\n<img src=x onerror="window.markdownInjected=true">\n\n[危险链接](javascript:alert(1))');
  const answer = page.locator('.agent-reply');
  await expect(answer).toBeVisible();
  await expect(answer.locator('script, img')).toHaveCount(0);
  await expect(answer.locator('a[href^="javascript:"]')).toHaveCount(0);
  expect(await page.evaluate(() => 'markdownInjected' in window)).toBeFalsy();
  expect(errors).toEqual([]);
});
