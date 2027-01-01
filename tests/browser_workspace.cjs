'use strict';
/* global loadingId -- Playwright evaluates the refresh checks in the Hub page. */
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, rmSync, writeFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { chromium } = require('playwright');
const scheduling = require('./browser_scheduling.cjs');

const directory = mkdtempSync(join(tmpdir(), 'joongi-workspace-panel-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-B', '-m', 'tests.fixtures.managed_hub', directory, 'workspace'],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'inherit'] },
);
let browser;

async function colimaView(url, connected) {
  const tab = await browser.newPage({ viewport: { width: 1680, height: 1050 } });
  const errors = [];
  tab.on('pageerror', (error) => errors.push(error.message));
  try {
    await tab.route('**/api/v1/state', async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      const work = json.workspace_runs;
      if (connected) {
        work.colima = {
          connected: true,
          managed: true,
          kubernetes: true,
          state: 'ready',
          lifecycle: '마지막 작업 정리 후 Hub가 켠 전용 VM만 중지합니다. 보존 볼륨은 남습니다.',
        };
        work.capacity = {
          cpu_host_millicores: 3200,
          cpu_vm_millicores: 0,
          memory_host_mib: 6144,
          memory_vm_mib: 2048,
          available: { cpu_millicores: 0, memory_mib: 1024, disk_mib: 3072 },
        };
        work.active_counts = { queued: 1 };
        work.jobs = [
          {
            id: 'mac-cpu',
            created: Math.trunc(Date.now() / 1000),
            name: 'check',
            profile: 'web',
            state: 'queued',
            backend: 'compose',
            kind: 'job',
            note: 'cpu_millicores_budget',
            allocation: { cpu_millicores: 100, memory_mib: 64, disk_mib: 128 },
            guidance:
              'VM의 CPU 여유가 부족합니다. VM 내부 부하를 확인하세요. CPU 요청 100m, 배정 가능 0m입니다. 예약 차감 전 호스트 3200m(보호분 1000m), VM 0m. 같은 작업을 다시 제출하지 마세요.',
          },
        ];
      } else {
        json.workspace_runs = {
          enabled: false,
          colima: { connected: false, state: 'not_configured' },
        };
      }
      await route.fulfill({ response, json });
    });
    await tab.goto(url);
    await tab.locator('#page[data-profile=global]').waitFor();
    await tab.getByLabel('작업 범위').selectOption('web');
    await tab.locator('#page[data-profile=web]').waitFor();
    await tab.getByRole('button', { name: '실행 작업', exact: true }).click();
    const live = tab.locator('#workspace-live');
    if (connected) {
      await live.getByText('Colima 전용 VM', { exact: true }).waitFor({ timeout: 6000 });
      const count = live.getByRole('button', { name: '시작·대기 1개 · 대기 작업 보기' });
      await count.waitFor({ timeout: 6000 });
      assert.equal(await count.getAttribute('aria-controls'), 'run-mac-cpu');
      assert.equal(await live.locator('#run-mac-cpu').count(), 1);
      const text = await live.innerText();
      for (const n of [
        '6144',
        '2048',
        '1024',
        '보존 볼륨',
        'VM의 CPU 여유',
        '배정 가능 0m',
        '다시 제출하지',
      ])
        assert(text.includes(n), text);
    } else {
      await live.getByText('Colima 연결 방법', { exact: true }).click({ timeout: 6000 });
      assert((await live.innerText()).includes('workspace colima attach dev'));
      assert.equal(await tab.locator('.workspace-launch button').count(), 0);
      assert.equal(await tab.locator('.workspace-launch').isVisible(), false);
    }
    for (const width of [1680, 390]) {
      await tab.setViewportSize({ width, height: 980 });
      assert(await tab.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      assert(await live.evaluate((e) => e.scrollWidth <= e.clientWidth + 1));
      if (process.env.COLIMA_UI_AUDIT)
        await tab.screenshot({
          path: join(
            process.env.COLIMA_UI_AUDIT,
            'colima-' + width + '-' + (connected ? 'ready' : 'setup') + '.png',
          ),
        });
      if (connected && process.env.COLIMA_UI_AUDIT) {
        const card = live.locator('#run-mac-cpu');
        await card.screenshot({
          path: join(process.env.COLIMA_UI_AUDIT, 'colima-' + width + '-waiting.png'),
        });
        await tab.evaluate(() => window.scrollTo(0, 0));
      }
    }
    assert.deepEqual(errors, []);
  } finally {
    await tab.close();
  }
}

async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('Workspace fixture startup timeout')), 15000);
    child.stdout.once('data', (data) => {
      clearTimeout(timer);
      accept(JSON.parse(String(data)));
    });
    child.once('error', reject);
  });
  const connection = require('node:crypto').randomBytes(32).toString('base64url');
  const mcp = async (name, args) => {
    const response = await fetch(fixture.url + '/mcp/projects/web', {
      method: 'POST',
      headers: {
        Authorization: 'Bearer ' + fixture.mcp_token,
        'X-Joongi-Connection': connection,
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
          _meta: {
            'io.modelcontextprotocol/protocolVersion': '2026-07-28',
            'io.modelcontextprotocol/clientCapabilities': { elicitation: { form: {} } },
          },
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
  await page.addInitScript(() => {
    const schedule = window.setInterval.bind(window);
    window.setInterval = (callback, delay, ...args) => {
      if (delay !== 4000) return schedule(callback, delay, ...args);
      window.pollWorkspace = callback;
      return schedule(() => {
        if (!window.manualPoll) callback(...args);
      }, delay);
    };
  });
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
  await page.reload();
  await page.locator('#profile-select option[value="web"]').waitFor({ state: 'attached' });
  assert.equal(await profile.inputValue(), 'web');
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
  await page.getByText('회수', { exact: true }).waitFor();
  assert(!(await page.content()).includes('dummy-for-browser'));
  assert.equal(
    (await mcp('hub_secret', { action: 'status', request_id: ticket.request_id })).status,
    'approved',
  );
  await page.getByText('회수', { exact: true }).click();
  await page.getByText('회수', { exact: true }).waitFor({ state: 'hidden' });
  await page.getByText('모두 회수', { exact: true }).waitFor();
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
  for (const alias of ['first', 'second']) {
    const pending = await mcp('hub_secret', {
      action: 'request',
      kind: 'password',
      mode: 'store',
      alias,
    });
    assert.equal(pending.status, 'pending');
  }
  await page.getByText('환경 새로고침', { exact: true }).click();
  const first = card.filter({ hasText: '요청 확인 · first' });
  const second = card.filter({ hasText: '요청 확인 · second' });
  await first.getByLabel('비밀번호', { exact: true }).fill('unsent-password');
  await second.getByLabel('비밀번호', { exact: true }).fill('second-password');
  await second.getByText('프로젝트에 저장', { exact: true }).click();
  await page.getByText('second · 비밀번호', { exact: true }).waitFor();
  assert.equal(await first.getByLabel('비밀번호', { exact: true }).inputValue(), 'unsent-password');
  assert(
    !(await page.evaluate(() =>
      JSON.stringify([localStorage, sessionStorage]).includes('unsent-password'),
    )),
  );
  await first.getByText('거절', { exact: true }).click();
  await page.getByText('dev 실행 준비 · 세션', { exact: false }).waitFor();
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
  await page.getByText('dev 실행 준비 · 세션', { exact: false }).waitFor({ state: 'hidden' });
  await page.getByText('dev · 실행 전', { exact: true }).waitFor();
  await page.getByText('이번 승인 회수', { exact: true }).waitFor();
  assert.equal(await page.getByText('모두 회수', { exact: true }).count(), 1);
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
  await profile.selectOption('global');
  await page.getByText('비밀 관리 켜기', { exact: true }).click();
  await page.getByText('새 비밀 등록', { exact: true }).click();
  const editorNew = page.locator('.vault-editor').filter({ hasText: 'OS 저장소에 등록' });
  await editorNew.getByLabel('별칭', { exact: true }).fill('shared');
  await editorNew.getByLabel('종류', { exact: true }).selectOption('password');
  await editorNew.getByLabel('비밀번호', { exact: true }).fill('shared-test-only');
  assert.equal(await editorNew.getByLabel('사용 방식', { exact: true }).inputValue(), 'store');
  await editorNew.getByText('OS 저장소에 등록', { exact: true }).click();
  await page.getByText('shared · 비밀번호', { exact: true }).waitFor();
  writeFileSync(join(directory, 'web', '.env'), 'TOKEN=unused\nMISSING=first\n');
  writeFileSync(
    join(directory, 'web', 'script.cjs'),
    "process.exit(process.env.TOKEN === 'shared-test-only' && process.env.MISSING === 'changed' ? 0 : 1)",
  );
  const bindings = {
    TOKEN: 'hub://global/shared/password?fallback=dotenv',
    MISSING: 'hub://global/not-set/key?fallback=dotenv',
  };
  const pendingRun = await mcp('hub_environment', {
    action: 'prepare',
    preset: 'worker',
    bindings,
  });
  assert.equal(pendingRun.status, 'pending');
  await profile.selectOption('web');
  const script = page.locator('.vault-editor').filter({ hasText: '이 구성 승인' });
  await script
    .getByLabel('실행 명령 (JSON 배열)')
    .fill(JSON.stringify([process.execPath, 'script.cjs']));
  for (const [key, source] of Object.entries(bindings))
    assert.equal(await script.getByLabel(key, { exact: true }).inputValue(), source);
  page.once('dialog', (d) => d.accept());
  await script.getByText('이 구성 승인', { exact: true }).click();
  await script.waitFor({ state: 'detached' });
  writeFileSync(join(directory, 'web', '.env'), 'TOKEN=unused\nMISSING=changed\n');
  const started = await mcp('hub_environment', {
    action: 'run',
    preset: 'worker',
    request_id: pendingRun.request_id,
  });
  assert.equal(started.status, 'running');
  assert.match(started.next, /Omit request_id/);
  const consumed = await mcp('hub_environment', {
    action: 'status',
    preset: 'worker',
    request_id: pendingRun.request_id,
  });
  assert.equal(consumed.status, 'unavailable');
  let result;
  for (let i = 0; i < 80; i++) {
    result = await mcp('hub_environment', { action: 'status', preset: 'worker' });
    if (result.status !== 'running') break;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  assert.equal(result.status, 'completed');
  assert(
    !JSON.stringify(await mcp('hub_environment', { action: 'inspect' })).includes(
      'shared-test-only',
    ),
  );
  const addEnv = page
    .locator('details')
    .filter({ has: page.getByText('실행 구성 추가', { exact: true }) })
    .last();
  await addEnv.locator('summary').first().click();
  const extra = addEnv.getByLabel('추가할 변수 이름');
  const addVariable = addEnv.getByText('변수 추가', { exact: true });
  for (const bad of ['NOT-VALID', 'TOKEN']) {
    await extra.fill(bad);
    await addVariable.click();
    assert.equal(await extra.inputValue(), bad);
    assert.equal(await extra.getAttribute('aria-invalid'), 'true');
    await page.locator('#notice.error').waitFor();
  }
  for (const key of ['argv', 'name', 'mode']) {
    await extra.fill(key);
    await addVariable.click();
    assert.equal(
      await addEnv.getByLabel(key, { exact: true }).evaluate((n) => n.tagName),
      'SELECT',
    );
  }
  await addEnv.getByLabel('실행 구성 이름').fill('manual');
  await addEnv
    .getByLabel('실행 명령 (JSON 배열)')
    .fill(JSON.stringify([process.execPath, 'script.cjs']));
  await addEnv.getByLabel('TOKEN', { exact: true }).selectOption('hub://global/shared/password');
  assert.match(
    await addEnv.locator('.binding-summary:visible').innerText(),
    /공용 · shared \/ password/,
  );
  await addEnv.getByLabel('MISSING', { exact: true }).selectOption('shared-fallback');
  await addEnv.getByLabel('MISSING 공용 별칭').fill('not-set');
  assert.equal(await addEnv.getByLabel('MISSING 키 필드').inputValue(), 'key');
  page.once('dialog', (d) => d.accept());
  writeFileSync(
    join(directory, 'web', '.env'),
    'TOKEN=unused\nMISSING=changed\nADDED=hub://global/shared/password\n',
  );
  await addEnv.getByText('실행 구성 저장', { exact: true }).click();
  const editEnv = page.getByText('manual 다시 설정', { exact: true });
  await editEnv.click();
  const edited = editEnv.locator('..');
  assert.equal(
    await edited.getByLabel('실행 명령 (JSON 배열)').inputValue(),
    JSON.stringify([process.execPath, 'script.cjs']),
  );
  assert.equal(
    await edited.getByLabel('TOKEN', { exact: true }).inputValue(),
    'hub://global/shared/password',
  );
  assert.equal(await edited.getByLabel('MISSING', { exact: true }).inputValue(), bindings.MISSING);
  assert.equal(await edited.getByLabel('ADDED', { exact: true }).inputValue(), 'skip');
  await colimaView(fixture.ui_url, false);
  await colimaView(fixture.ui_url, true);
  await page.bringToFront();
  await page.getByRole('button', { name: '실행 작업', exact: true }).click();
  const settings = page.getByText('설정과 제안', { exact: true });
  await settings.click();
  await page.getByLabel('구성 이름').fill('example');
  assert.equal(await page.getByLabel('대기 작업 실행 순서').count(), 0);
  await settings.click();
  await settings.click();
  assert.equal(await page.getByLabel('구성 이름').inputValue(), 'example');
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
  await page.evaluate(() => {
    window.manualPoll = true;
  });
  await page.waitForFunction(() => loadingId === null);
  let triggered = false;
  await page.route(
    '**/api/v1/state',
    async (route) => {
      // Trigger the real poll handler while the foreground response is still in flight.
      await page.evaluate(() => window.pollWorkspace());
      triggered = true;
      await route.continue();
    },
    { times: 1 },
  );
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
  assert(triggered, 'The foreground refresh must overlap a scheduled poll');
  assert.equal((await mcp('hub_workspace_status', {})).presets.length, 3);
  await settings.click();
  await page.getByLabel('구성 이름').fill('unsaved');
  await page.getByLabel('로컬 이미지').fill('draft:dev');
  const secondTab = await browser.newPage();
  try {
    await secondTab.goto(fixture.ui_url);
    await secondTab.locator('#page[data-profile=global]').waitFor();
    await secondTab.getByLabel('작업 범위').selectOption('web');
    await secondTab.locator('#page[data-profile=web]').waitFor();
    await secondTab.getByRole('button', { name: '실행 작업', exact: true }).click();
    await secondTab.getByText('설정과 제안', { exact: true }).click();
    await secondTab.getByLabel('구성 이름').fill('another');
    await secondTab.getByLabel('로컬 이미지').fill('another:dev');
    await secondTab.getByRole('button', { name: '설정 저장' }).click();
    await secondTab.getByText('설정을 저장했습니다.', { exact: true }).waitFor();
  } finally {
    await secondTab.close();
  }
  await page.bringToFront();
  await page.evaluate(() => window.pollWorkspace());
  await page.getByRole('button', { name: '실행 구성 다시 보기' }).click();
  assert.equal(await page.getByLabel('구성 이름').inputValue(), 'unsaved');
  assert.equal(await page.getByLabel('로컬 이미지').inputValue(), 'draft:dev');
  assert.equal(await page.locator('.workspace-launch option[value="another"]').count(), 1);
  await settings.click();
  await page.getByLabel('실행 구성', { exact: true }).selectOption('dev');
  await page.getByText('프로젝트 볼륨', { exact: true }).click();
  await page.getByText('dev / web', { exact: true }).waitFor();
  // A late timer response must not hide a job submitted while it was in flight.
  let unblock;
  const hold = new Promise((resolve) => {
    unblock = resolve;
  });
  let observed;
  const captured = new Promise((resolve) => {
    observed = resolve;
  });
  await page.route(
    '**/api/v1/state',
    async (route) => {
      const response = await route.fetch();
      observed();
      await hold;
      await route.fulfill({ response });
    },
    { times: 1 },
  );
  await page.evaluate(() => window.pollWorkspace());
  const jobs = page.locator('[data-job]');
  try {
    await Promise.race([
      captured,
      new Promise((_, reject) => {
        setTimeout(() => reject(Error('The scheduled refresh did not start')), 8000).unref();
      }),
    ]);
    await page.getByRole('button', { name: '실행 요청' }).click();
    await jobs.getByText('대기 중', { exact: true }).waitFor({ timeout: 6000 });
  } finally {
    unblock();
    await page.evaluate(() => {
      window.manualPoll = false;
    });
  }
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
  await scheduling.queueView(page, queued);
  const denied = await mcp('hub_workspace_stop', { id: queued.id });
  assert(denied.code < 0, "An MCP session cannot stop the owner's job");
  const guardedStop = page.waitForRequest((r) => r.url().endsWith('/api/v1/workspace/stop'));
  await jobs.getByRole('button', { name: '작업 취소' }).click();
  assert.deepEqual((await guardedStop).postDataJSON(), { id: queued.id, if_state: 'queued' });
  await jobs.getByText('취소됨', { exact: true }).waitFor();
  assert(await page.locator('details[open]').getByText('프로젝트 볼륨').isVisible());

  const previous = page.locator(`[data-job="${queued.id}"]`);
  const record = previous.getByText('실행 기록', { exact: true });
  await record.click();
  await previous.locator('details[open] pre').waitFor();
  await record.focus();
  const submitted = await mcp('hub_workspace_submit', { preset: 'dev' });
  await page.evaluate(() => window.pollWorkspace());
  const cancelSubmitted = page
    .locator(`[data-job="${submitted.id}"]`)
    .getByRole('button', { name: '작업 취소' });
  await cancelSubmitted.waitFor({ timeout: 6000 });
  assert(await previous.locator('details[open] pre').isVisible());
  assert(await record.evaluate((el) => el === document.activeElement));
  assert.equal(
    await overview
      .getByRole('button', { name: /대기 작업 보기/ })
      .locator('strong')
      .innerText(),
    '1',
  );
  await page.getByLabel('작업 범위').selectOption('global');
  await settings.click();
  await page.getByLabel('실행 순서 비교', { exact: true }).waitFor();
  assert(await page.getByLabel('실행 순서 비교', { exact: true }).isDisabled());
  await page.getByLabel('세션 자동 회수', { exact: true }).check();
  assert.equal(
    JSON.parse(await page.getByLabel('설정 JSON', { exact: true }).inputValue()).policy.auto_worker,
    true,
  );
  await settings.click();
  const pauseRequests = page.getByRole('button', { name: '새 작업 일시 중지' });
  let pauseLocked = false;
  await page.route(
    '**/api/v1/workspace/pause',
    async (route) => {
      try {
        await page.evaluate(() => window.pollWorkspace());
        await page.waitForFunction(() => loadingId === null);
        pauseLocked = await pauseRequests.isDisabled();
      } finally {
        await route.continue();
      }
    },
    { times: 1 },
  );
  await pauseRequests.click();
  await page.getByText('새 작업 일시 중지 중', { exact: true }).waitFor();
  assert(pauseLocked, 'A timer must not enable a second click while pause is pending');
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
  await scheduling.policyEditor(page, mcp);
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
  await require('./browser_delegation.cjs')({ page, directory, mcp });
  await require('./browser_host_review.cjs')({ page, directory, mcp });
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
