'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, rmSync, readFileSync, existsSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { chromium } = require('playwright');

const directory = mkdtempSync(join(tmpdir(), 'joongi-start-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-B', '-m', 'tests.fixtures.managed_hub', directory, 'setup'],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'inherit'] },
);
let browser;

async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('Setup fixture startup timeout')), 15000);
    child.stdout.once('data', (data) => {
      clearTimeout(timer);
      accept(JSON.parse(String(data)));
    });
    child.once('error', reject);
  });
  const mcp = async (name, args) => {
    const response = await fetch(fixture.url + '/mcp', {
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
  const context = await browser.newContext({
    viewport: { width: 1336, height: 1000 },
  });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  page.setDefaultTimeout(9000);
  const root = join(fixture.project, 'aurora');
  const outcome = join(root, 'ran');
  const approve = page.getByRole('button', { name: '승인하고 실행' });
  let approvals = 0;
  page.on('request', (req) => {
    if (
      req.url().endsWith('/api/v1/project-setup') &&
      req.method() === 'POST' &&
      req.postDataJSON().action === 'approve'
    )
      approvals++;
  });
  await page.goto(fixture.setup_url);
  await approve.waitFor();
  const card = page.locator('.setup-card').first();
  assert.match(await card.innerText(), /외부 예상 150(?:\.0)? KRW/);
  assert.match(await card.innerText(), /2\.5 KRW × 60회/);
  const marker = (await card.innerText()).match(/요청 [a-f0-9]{8}/)?.[0];
  assert(marker);
  assert.match(await card.innerText(), /까지 검토/);
  assert.match(await card.innerText(), /main\.py/);
  assert.equal(
    await card.getByLabel('BILLING_API_KEY 출처').inputValue(),
    'hub://global/billing/key',
  );
  assert.equal(await card.getByLabel('SESSION_SECRET 출처').inputValue(), 'generate');
  assert(!(await page.content()).includes('sample-only'));
  const mode = card.getByLabel('이 프로젝트에서 쓸 공용 항목');
  assert.equal(await mode.inputValue(), 'all');
  assert(!existsSync(outcome));
  const capture = process.env.JOONGI_SETUP_CAPTURE;
  const fit = async () =>
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await fit();
  if (capture) {
    await page.setViewportSize({ width: 1336, height: 1440 });
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: capture + '/setup.png', fullPage: true });
    const { x, y, width, height } = await card.boundingBox();
    await page.screenshot({
      path: capture + '/project-setup.png',
      clip: { x: x - 22, y: y - 22, width: width + 44, height: height + 44 },
    });
  }
  await page.setViewportSize({ width: 375, height: 820 });
  await fit();
  if (capture) await page.screenshot({ path: capture + '/mobile.png', fullPage: true });
  await mode.selectOption('none');
  assert.equal(await card.locator('.choice-list input:checked').count(), 0);
  await card.getByLabel('BILLING_API_KEY 출처').selectOption('omit');
  await card.locator('.setup-edit summary').click();
  await card.getByRole('button', { name: '명령 다시 확인' }).click();
  await card.getByText('다시 검토했습니다.', { exact: false }).waitFor();
  await card.locator('.setup-edit summary').click();
  await card.getByRole('button', { name: '+ 인수', exact: true }).click();
  await card.getByLabel('명령 인수', { exact: true }).last().fill('revised');
  assert(await approve.isDisabled());
  await card.getByRole('button', { name: '다시 검토', exact: true }).click();
  await card
    .locator('.setup-command')
    .getByText('revised', { exact: false })
    .or(card.getByText(/main\.py revised/))
    .first()
    .waitFor();
  assert.equal(await mode.inputValue(), 'none');
  assert.equal(await card.getByLabel('BILLING_API_KEY 출처').inputValue(), 'omit');
  await card.getByLabel('BILLING_API_KEY 출처').selectOption('hub://global/billing/key');
  await mode.selectOption('some');
  await card.getByLabel('engineering-playbook', { exact: true }).check();
  await card.getByLabel('usual-korean', { exact: true }).uncheck();
  let release;
  const paused = new Promise((done) => (release = done));
  await page.route('**/api/v1/project-setup', async (route) => {
    const req = route.request();
    if (req.method() === 'POST' && req.postDataJSON().action === 'approve') await paused;
    await route.continue();
  });
  await approve.click();
  try {
    assert(await mode.isDisabled());
    assert(await card.getByLabel('BILLING_API_KEY 출처').isDisabled());
    assert.equal(await card.locator('input:enabled,select:enabled,button:enabled').count(), 0);
  } finally {
    release();
  }
  await page.getByText('실행 완료', { exact: true }).waitFor();
  assert.equal(approvals, 1);
  assert((await card.innerText()).includes(marker));
  assert.match(await card.innerText(), /종료 코드 0/);
  assert.equal(readFileSync(outcome, 'utf8').trim(), 'started');
  const record = JSON.parse(readFileSync(join(directory, 'state/projects.json'), 'utf8'))[0];
  assert(!record.common_skills.includes('usual-korean'));
  assert(record.common_skills.length >= 1);
  await page.setViewportSize({ width: 1280, height: 960 });
  await page.goto(fixture.ui_url);
  const result = await mcp('hub_project_setup', { action: 'propose', root, intent: 'preview' });
  assert.equal(result.status, 'pending');
  assert.equal(result.browser_opened, false);
  await page.getByRole('button', { name: '프로젝트 범위', exact: true }).click();
  await page.getByRole('button', { name: '내용 확인', exact: true }).click();
  await page.getByText('변경 사항 미리보기', { exact: true }).waitFor();
  assert.equal(await approve.count(), 0);
  await page.getByText(/외부 요금 미정/).waitFor();
  await page.getByText('미리보기에서는 키를 전달하지 않습니다.').waitFor();
  assert.equal(await page.getByText(/최대 1시간 실행/).count(), 0);
  assert.equal(await page.locator('.setup-card input[type=password]').count(), 0);
  await page.getByRole('button', { name: '확인하고 닫기' }).click();
  await page.getByText('확인 완료', { exact: true }).waitFor();
  const status = await mcp('hub_project_setup', {
    action: 'status',
    request_id: result.request_id,
  });
  assert.equal(status.status, 'reviewed');
  assert.equal(status.changed, false);
  const again = await mcp('hub_project_setup', {
    action: 'propose',
    root,
    intent: 'run',
    bindings: { BILLING_API_KEY: 'input' },
  });
  await page.getByRole('button', { name: '내용 확인', exact: true }).click();
  const second = await context.newPage();
  await second.goto(fixture.ui_url);
  await second.getByRole('button', { name: '프로젝트 범위', exact: true }).click();
  await second.getByRole('button', { name: '내용 확인', exact: true }).click();
  await second.getByLabel('BILLING_API_KEY 값').fill('sample-only');
  let resume;
  const held = new Promise((done) => {
    resume = done;
  });
  await second.route('**/api/v1/project-setup', async (route) => {
    if (route.request().method() === 'GET') await held;
    await route.continue();
  });
  await page.getByLabel('BILLING_API_KEY 값').fill('sample-only');
  await page.getByLabel('BILLING_API_KEY 값').press('Enter');
  assert.equal(approvals, 2);
  await page.getByRole('button', { name: '거절', exact: true }).click();
  await page.getByText('거절됨', { exact: true }).waitFor();
  await page
    .locator('.setup-card[data-status=denied]')
    .getByRole('button', { name: '목록에서 닫기' })
    .click();
  await page.getByText('거절됨', { exact: true }).waitFor({ state: 'detached' });
  resume();
  await second.getByText(/다른 창에서 처리했거나/).waitFor({ timeout: 9000 });
  assert.equal(await second.getByLabel('BILLING_API_KEY 값').count(), 0);
  await second.close();
  assert.equal(
    (await mcp('hub_project_setup', { action: 'status', request_id: again.request_id })).status,
    'denied',
  );
  assert.equal(readFileSync(outcome, 'utf8').trim(), 'started');
  assert.deepEqual(errors, []);
  console.log('Project setup approval, global key, mobile, HTTP preview and refusal passed.');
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
