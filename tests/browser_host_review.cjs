'use strict';

const assert = require('node:assert/strict');
const { existsSync } = require('node:fs');
const { join } = require('node:path');

// Direct HTTP has no trusted prompt. Only the owner panel can approve changes.
module.exports = async function hostReview({ page, directory, mcp }) {
  page.setDefaultTimeout(12000);
  const press = (name) => page.getByRole('button', { name, exact: true }).click();
  const profile = page.locator('#profile-select');
  const inspect = async (element, name) => {
    for (const width of [320, 390, 800, 1360]) {
      await page.setViewportSize({ width, height: 980 });
      await element.scrollIntoViewIfNeeded();
      assert(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        name + ' ' + width,
      );
      if (process.env.JOONGI_REVIEW_CAPTURE && [390, 1360].includes(width)) {
        await element.screenshot({
          path: join(process.env.JOONGI_REVIEW_CAPTURE, name + '-' + width + '.png'),
        });
      }
    }
  };
  await profile.selectOption('global');
  await page.getByText('새 비밀 등록', { exact: true }).click();
  const add = page.locator('.vault-editor').filter({ hasText: 'OS 저장소에 등록' });
  await add.getByLabel('별칭', { exact: true }).fill('billing');
  await add.getByLabel('종류', { exact: true }).selectOption('api_key');
  await add.getByLabel('사용 방식', { exact: true }).selectOption('https');
  await add.getByLabel('사용 대상', { exact: true }).fill('https://example.org/health');
  await add.getByLabel('API Key', { exact: true }).fill('fixture-key-never-display');
  await add.getByText('OS 저장소에 등록', { exact: true }).click();
  await page.getByText('billing · API Key', { exact: true }).waitFor();
  const ticket = await mcp('hub_secret', {
    action: 'request',
    alias: 'billing',
    kind: 'api_key',
    scope: 'global',
    lifetime: 'once',
  });
  assert.equal(ticket.status, 'pending');
  assert.equal(ticket.host_review, undefined);
  await profile.selectOption('web');
  const check = page.locator('.vault-section').filter({ hasText: '공용 키 사용 · billing' });
  await check.waitFor();
  assert((await check.innerText()).includes('https://example.org/health'));
  assert(!(await check.innerText()).includes('api.example.com'));
  assert.equal(await check.locator('input[type=password]').count(), 0);
  assert(!(await page.content()).includes('fixture-key-never-display'));
  await inspect(check, 'shared-check');
  await check.getByText('사용 승인', { exact: true }).click();
  await check.waitFor({ state: 'hidden' });
  const request = { request_id: ticket.request_id };
  assert.equal((await mcp('hub_secret', { action: 'status', ...request })).remaining, 1);
  await mcp('hub_secret', { action: 'release', ...request });
  const plan = await mcp('hub_skills_plan', {
    operation: 'install',
    agents: ['codex'],
    names: ['usual-korean'],
  });
  assert.equal(plan.status, 'planned');
  const install = await mcp('hub_skills_apply', plan.arguments);
  const reg = await mcp('hub_connect', {
    server: 'demo',
    url: 'https://example.org/mcp',
    auth: 'oauth',
  });
  assert.equal(reg.status, 'pending');
  assert.equal(install.status, 'pending');
  const status = (row) => mcp('hub_approval_status', { approval_id: row.approval_id });
  const dest = join(directory, 'web', '.agents', 'skills', 'usual-korean', 'SKILL.md');
  assert(!existsSync(dest));
  await press('MCP 연결');
  const panel = page.locator('#pending-approvals');
  const changed = panel.locator('.form-panel').filter({ hasText: '스킬 변경' });
  const server = panel.locator('.form-panel').filter({ hasText: 'MCP 서버 등록' });
  await server.waitFor();
  assert((await changed.innerText()).includes('usual-korean'));
  assert((await server.innerText()).includes('https://example.org/mcp'));
  await inspect(panel, 'management');
  await server.getByRole('button', { name: '거절', exact: true }).click();
  await server.waitFor({ state: 'hidden' });
  assert.equal((await status(reg)).status, 'denied');
  const applied = page.waitForResponse(
    (r) =>
      r.url().includes('/api/v1/approvals/' + install.approval_id) &&
      r.request().method() === 'POST',
  );
  await changed.getByRole('button', { name: '승인하고 적용', exact: true }).click();
  const result = await applied;
  assert(result.ok(), await result.text());
  assert.equal((await result.json()).status, 'applied');
  await changed.waitFor({ state: 'hidden' });
  assert.equal((await status(install)).status, 'applied');
  assert(existsSync(dest));
  assert(!existsSync(join(directory, 'home', '.agents', 'skills', 'usual-korean', 'SKILL.md')));
};
