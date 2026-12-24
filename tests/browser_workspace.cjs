'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { chromium } = require('playwright');

const directory = mkdtempSync(join(tmpdir(), 'joongi-workspace-panel-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-B', '-m', 'tests.fixtures.managed_hub', directory, 'workspace'],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'inherit'] },
);
let browser;

async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('Workspace fixture startup timeout')), 15000);
    child.stdout.once('data', (data) => {
      clearTimeout(timer);
      accept(JSON.parse(String(data)));
    });
    child.once('error', reject);
  });
  const mcp = async (name, args) => {
    const response = await fetch(fixture.url + '/mcp/projects/web', {
      method: 'POST',
      headers: {
        Authorization: 'Bearer ' + fixture.mcp_token,
        'Content-Type': 'application/json',
        Accept: 'application/json, text/event-stream',
      },
      body: JSON.stringify({
        jsonrpc: '2.0',
        id: 1,
        method: 'tools/call',
        params: {
          name,
          arguments: args,
          _meta: { 'io.modelcontextprotocol/protocolVersion': '2026-07-28' },
        },
      }),
    });
    assert.equal(response.status, 200);
    const data = await response.json();
    if (data.error) return data.error;
    return JSON.parse(data.result.content[0].text);
  };
  browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}),
    args: ['--no-sandbox'],
  });
  const page = await browser.newPage({
    viewport: { width: 1336, height: 1000 },
  });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto(fixture.ui_url);
  const profile = page.locator('#profile-select');
  await profile.waitFor();
  assert.ok(await profile.evaluate((e) => parseFloat(getComputedStyle(e).paddingInlineEnd) >= 36));
  const disclosure = page.locator('.workspace-panel details > summary').first();

  await page.getByRole('button', { name: '프로젝트 자료', exact: true }).click();
  const path = page.getByLabel('위키 문서 경로');
  await path.fill('.local/wiki/private.md');
  await page.getByRole('button', { name: '공유 미리보기' }).click();
  await page.getByRole('alert').getByText('출처 프로젝트의 docs/wiki', { exact: false }).waitFor();
  await path.fill('docs/wiki/auth.md');
  await page.getByRole('button', { name: '공유 미리보기' }).click();
  await page.locator('pre').getByText('<strong>공유 본문</strong>', { exact: false }).waitFor();
  assert.equal(await page.locator('pre strong').count(), 0);
  await page.getByRole('button', { name: '이 사본 공유' }).click();
  await page.getByRole('button', { name: '공유 철회' }).waitFor();
  const identity = (await mcp('hub_context_search', { query: 'oauth' }))[0].id;
  assert((await mcp('hub_context_read', { id: identity })).content.includes('공유 본문'));
  await page.getByRole('button', { name: '공유 철회' }).click();
  await page.getByText('공유된 문서가 없습니다.', { exact: true }).waitFor();
  assert.equal((await mcp('hub_context_read', { id: identity })).code, -32602);

  await page.getByLabel('작업 범위').selectOption('web');
  await page.getByRole('button', { name: '파일 용량 확인' }).click();
  await page.getByText('개인 위키 ·', { exact: false }).waitFor();
  const launch = await mcp('hub_environment', {
    action: 'prepare',
    preset: 'dev',
    bindings: { EXTRA_KEY: 'input' },
  });
  assert.equal(launch.status, 'pending');
  const ticket = await mcp('hub_secret', {
    action: 'request',
    alias: 'billing',
    kind: 'api_key',
    mode: 'https',
    target: 'https://api.example.com/v1/me',
    env: { BILLING_KEY: 'key' },
    expires_at: Date.parse('2098-05-01T09:00') / 1000,
  });
  assert.equal(ticket.status, 'pending');
  await page.route('**/api/v1/secrets*', async (route) => {
    if (route.request().method() !== 'GET') return route.continue();
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), storage: 'linux-secret-service' },
    });
  });
  await page.getByRole('button', { name: '비밀 관리', exact: true }).click();
  await page.getByText('비밀 관리 켜기', { exact: true }).click();
  const card = page.locator('.vault-section').filter({ hasText: '요청 확인' });
  await card.getByText('사용 설정 변경').click();
  assert.equal(await card.getByLabel('사용 대상').inputValue(), 'https://api.example.com/v1/me');
  assert.equal(await card.getByLabel('API Key 연결 변수').inputValue(), 'BILLING_KEY');
  await card.getByText('사용 설정 변경').click();
  await card.getByLabel('API Key', { exact: true }).fill('dummy-for-browser');
  await page.setViewportSize({ width: 360, height: 800 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  if (process.env.VAULT_SCREEN) {
    await page.setViewportSize({ width: 1050, height: 1050 });
    await page.evaluate(() => document.activeElement?.blur());
    await card.evaluate((node) => {
      const frame = document.createElement('div');
      frame.id = 'vault-shot';
      Object.assign(frame.style, { padding: '30px', background: '#f5f7fc', maxWidth: '780px' });
      node.before(frame);
      frame.append(node);
    });
    const frame = page.locator('#vault-shot');
    await frame.screenshot({ path: process.env.VAULT_SCREEN });
    await frame.evaluate((node) => node.replaceWith(node.firstElementChild));
  }
  assert.equal(await card.getByLabel('사용 만료 시각 (선택)').inputValue(), '2098-05-01T09:00');

  await card.getByText('사용 승인', { exact: true }).click();
  await page.getByText('사용 중인 권한', { exact: true }).waitFor();
  assert(!(await page.content()).includes('dummy-for-browser'));
  assert.equal(
    (await mcp('hub_secret', { action: 'status', request_id: ticket.request_id })).status,
    'approved',
  );
  await page.getByText('회수', { exact: true }).click();
  await page.getByText('사용 중인 권한', { exact: true }).waitFor({ state: 'hidden' });
  assert.equal(
    (await mcp('hub_secret', { action: 'status', request_id: ticket.request_id })).status,
    'unavailable',
  );
  await page.getByRole('button', { name: '교체 예약' }).click();
  const editor = page.locator('.vault-editor').filter({ hasText: '예약 저장' });
  await editor.getByLabel('API Key', { exact: true }).fill('dummy-next');
  await editor.getByLabel('교체 시각').fill('2098-04-30T09:00');
  page.once('dialog', (d) => d.accept());
  await editor.getByText('예약 저장').click();
  const cancel = page.getByRole('button', { name: '예약 취소' });
  await cancel.waitFor();
  assert((await mcp('hub_secret', { action: 'list' })).items[0].next_rotation);
  assert(!(await page.content()).includes('dummy-next'));
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  page.once('dialog', (d) => d.accept());
  const localOnly = await mcp('hub_secret', {
    action: 'request',
    alias: 'reports',
    kind: 'bearer',
    mode: 'project',
    env: { REPORT_TOKEN: 'token' },
    preset: 'report',
  });
  assert.equal(localOnly.status, 'pending');
  await cancel.click();
  await cancel.waitFor({ state: 'hidden' });
  await card.getByText('프로젝트에 저장', { exact: true }).waitFor();
  assert.equal(await card.getByLabel('사용 대상').isVisible(), false);
  assert((await card.innerText()).includes('REPORT_TOKEN'));
  await card.getByLabel('토큰', { exact: true }).fill('dummy-project-only');
  await card.getByText('프로젝트에 저장', { exact: true }).click();
  await card.waitFor({ state: 'hidden' });
  assert.equal(
    (await mcp('hub_secret', { action: 'status', request_id: localOnly.request_id })).status,
    'stored',
  );
  assert.equal(
    (await mcp('hub_secret', { action: 'use', request_id: localOnly.request_id })).code,
    -32602,
  );
  await page.getByText('dev 실행 준비', { exact: true }).waitFor();
  const recipe = page
    .locator('.vault-section')
    .filter({ hasText: 'dev 실행 준비' })
    .locator('details[open]')
    .first();
  await recipe
    .getByLabel('실행 명령 (JSON 배열)')
    .fill(JSON.stringify([process.execPath, '--version']));
  assert.equal(
    await recipe.getByLabel('BILLING_KEY', { exact: true }).inputValue(),
    'hub://project/billing/key',
  );
  assert.equal(await recipe.getByLabel('EXTRA_KEY', { exact: true }).inputValue(), 'input');
  await recipe.getByLabel('EXTRA_KEY', { exact: true }).selectOption('skip');
  await recipe.getByLabel('BILLING_KEY', { exact: true }).selectOption('input');
  if (process.env.ENV_SCREEN) {
    await page.setViewportSize({ width: 900, height: 1150 });
    await page.evaluate(() => document.activeElement?.blur());
    const panel = page.locator('.vault-section').filter({ hasText: 'dev 실행 준비' });
    await panel
      .getByText(/joongi-workspace-panel/)
      .first()
      .evaluate((node) => {
        node.textContent = '/projects/demo';
      });
    const cmd = recipe.getByLabel('실행 명령 (JSON 배열)');
    const previous = await cmd.inputValue();
    await cmd.fill('["npm", "run", "dev"]');
    await page.evaluate(() => document.activeElement?.blur());
    await panel.evaluate((node) => {
      node.style.margin = '24px';
      node.style.boxShadow = '0 0 0 22px #f5f7fc';
    });
    const box = await panel.boundingBox();
    const scroll = await page.evaluate(() => window.scrollY);
    await page.screenshot({
      path: process.env.ENV_SCREEN,
      fullPage: true,
      clip: {
        x: box.x - 20,
        y: box.y + scroll - 20,
        width: box.width + 40,
        height: box.height + 40,
      },
    });
    await cmd.fill(previous);
  }
  await recipe.getByLabel('BILLING_KEY 값').fill('dev-dummy');
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await recipe.getByText('이 구성 승인', { exact: true }).click();
  await page.getByText('dev 실행 준비', { exact: true }).waitFor({ state: 'hidden' });
  assert.equal(
    (
      await mcp('hub_environment', {
        action: 'status',
        preset: 'dev',
        request_id: launch.request_id,
      })
    ).status,
    'approved',
  );
  assert.equal(
    (await mcp('hub_environment', { action: 'run', preset: 'dev', request_id: launch.request_id }))
      .status,
    'running',
  );
  await page.setViewportSize({ width: 1336, height: 1000 });
  await page.getByRole('button', { name: '실행 작업', exact: true }).click();
  const settings = page.getByText('설정과 제안', { exact: true });
  await settings.click();
  await page.getByLabel('구성 이름').fill('example');
  await page.getByLabel('로컬 이미지').fill('example:dev');
  await page.getByRole('button', { name: '설정 저장' }).click();
  await page.getByText('설정을 저장했습니다.', { exact: true }).waitFor();
  assert((await mcp('hub_workspace_status', {})).presets.some((p) => p.name === 'example'));
  const proposal = await mcp('hub_workspace_configure', {
    change: {
      presets: {
        inspect: {
          kind: 'job',
          backend: 'compose',
          components: { test: { image: 'example:dev' } },
        },
      },
    },
  });
  assert.equal(proposal.status, 'pending');
  await settings.click();
  const accept = page.getByRole('button', { name: '제안 승인 및 저장' });
  await accept.waitFor();
  assert(await accept.isDisabled());
  await page.getByLabel('변경 범위와 실행 권한을 확인했습니다.').check();
  await accept.click();
  await accept.waitFor({ state: 'detached', timeout: 6000 }).catch(async (e) => {
    console.error(await page.locator('#notice').innerText());
    throw e;
  });
  assert.equal(
    (
      await mcp('hub_workspace_configure', {
        proposal_id: proposal.proposal_id,
      })
    ).status,
    'accepted',
  );
  assert.equal((await mcp('hub_workspace_status', {})).presets.length, 3);
  await page.getByLabel('실행 구성', { exact: true }).selectOption('dev');
  await page.getByText('프로젝트 볼륨', { exact: true }).click();
  await page.getByText('dev / web', { exact: true }).waitFor();
  await page.getByRole('button', { name: '실행 요청' }).click();
  const jobs = page.locator('[data-job]');
  await jobs.getByText('대기 중', { exact: true }).waitFor();
  assert(!(await page.locator('#workspace-live').innerText()).includes('null'));
  const overview = page.getByLabel('실행 현황');
  await overview.getByText('시작·대기').waitFor();
  assert.ok(
    await disclosure.evaluate((e) => {
      const style = getComputedStyle(e);
      return (
        parseFloat(style.columnGap) >= 12 && parseFloat(getComputedStyle(e, '::after').width) >= 8
      );
    }),
  );
  if (process.env.HUB_UI_AUDIT)
    await page.locator('.workspace-panel').screenshot({ path: process.env.HUB_UI_AUDIT });
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.setViewportSize({ width: 1336, height: 1000 });
  const queued = (await mcp('hub_workspace_status', {})).jobs[0];
  await mcp('hub_workspace_stop', { id: queued.id });
  await jobs.getByText('취소됨', { exact: true }).waitFor();
  assert(await page.locator('details[open]').getByText('프로젝트 볼륨').isVisible());

  const submitted = await mcp('hub_workspace_submit', { preset: 'dev' });
  await page.getByLabel('작업 범위').selectOption('global');
  await settings.click();
  await page.getByLabel('세션 자동 회수', { exact: true }).check();
  assert.equal(
    JSON.parse(await page.getByLabel('설정 JSON', { exact: true }).inputValue()).policy.auto_worker,
    true,
  );
  await settings.click();
  await page.getByRole('button', { name: '새 작업 일시 중지' }).click();
  await page.getByText('새 작업 일시 중지 중', { exact: true }).waitFor();
  assert.equal((await mcp('hub_workspace_status', {})).policy.pause_new, true);
  await page.getByRole('button', { name: '새 작업 받기' }).click();
  await page
    .locator(`[data-job="${submitted.id}"]`)
    .getByRole('button', { name: '작업 취소' })
    .click();
  await page.locator(`[data-job="${submitted.id}"]`).getByText('취소됨', { exact: true }).waitFor();
  assert.equal((await mcp('hub_workspace_status', { id: submitted.id })).state, 'cancelled');
  const mod = await mcp('hub_module_propose', {
    module: 'observability',
    enabled: true,
  });
  assert.equal(mod.status, 'pending');
  await settings.click();
  await accept.waitFor();
  await page.getByLabel('변경 범위와 실행 권한을 확인했습니다.').check();
  await accept.click();
  await accept.waitFor({ state: 'detached', timeout: 6000 }).catch(async (e) => {
    console.error(await page.locator('#notice').innerText());
    throw e;
  });
  assert.equal((await mcp('hub_workspace_capacity', {})).modules.observability.enabled, true);
  await page.getByText('실측 통계와 공용 서비스', { exact: true }).click();
  await page.getByText('자원 실측 · 켜짐', { exact: true }).waitFor();
  if (process.env.JOONGI_MONITOR_CAPTURE)
    await page
      .locator('.workspace-panel details[open]')
      .first()
      .screenshot({ path: process.env.JOONGI_MONITOR_CAPTURE });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#menu-all').click();
  await page.getByRole('button', { name: '프로젝트 자료', exact: true }).click();
  await page.getByLabel('보내는 프로젝트').waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  if (process.env.JOONGI_WORKSPACE_CAPTURE) {
    await page.screenshot({
      path: process.env.JOONGI_WORKSPACE_CAPTURE,
      fullPage: true,
    });
  }
  assert.deepEqual(errors, []);
  console.log('Workspace panel and project-scoped MCP controls passed.');
}

main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    await browser?.close();
    if (child.exitCode === null) {
      child.kill();
      await once(child, 'exit');
    }
    rmSync(directory, { recursive: true, force: true });
  });
