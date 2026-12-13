import { expect, test } from '@playwright/test';

test('普通重启在中台等待确认，勾选后才提交强制授权', async ({ page }) => {
  const robot = { id: 'fixture-pc', hostname: 'FIXTURE-PC', name: 'Robot', status: 'ONLINE', revoked: false, profile: { alias: 'fixture' } };
  const command = { type: 'computer.reboot', operation_id: 'fixture-op', task_id: 'fixture-task', status: 'AWAITING_CONFIRMATION', force_apps_closed: false };
  const run = { id: 'fixture-run', robot_id: robot.id, robot_name: robot.hostname, status: 'COMMAND_SUBMITTED', reply: '请在中台确认强制关闭应用并重启，未保存内容可能丢失。', steps: [], command };
  const conversation = { id: 'fixture-chat', title: 'Synthetic reboot only', messages: [{ id: 'm', role: 'user', content: '@fixture 重启电脑', run_ids: [run.id] }], runs: [run] };
  const writes: unknown[] = [];
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/confirm')) { writes.push(route.request().postDataJSON()); command.status = 'PREPARING'; return route.fulfill({ json: command }); }
    return route.fulfill({ json: path === '/api/bootstrap' ? { initialized: true, version: '0.4.2' }
      : path === '/api/me' ? { id: 'admin', username: 'tester', role: 'admin' }
      : path === '/api/robots' ? [robot] : path === '/api/overview' ? { model_configured: true }
      : path === '/api/conversations/fixture-chat' ? conversation : [] });
  });
  await page.goto('/#chat/fixture-chat');
  await page.getByRole('button', { name: '确认强制重启', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '确认重启 · FIXTURE-PC' });
  await expect(dialog).toContainText('未保存');
  const confirm = dialog.getByRole('button', { name: '确认并重启', exact: true });
  await expect(confirm).toBeDisabled();
  expect(writes).toHaveLength(0);
  await dialog.getByRole('checkbox').check();
  await confirm.click();
  expect(writes).toEqual([{ force_apps_closed: true }]);
  await expect(dialog).toHaveCount(0);
});
