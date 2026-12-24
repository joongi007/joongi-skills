/* Real settings UI: explicit transports, scoped registration and Windows/WSL output. */
'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdtempSync, rmSync, readFileSync } = require('node:fs');
const { join, resolve } = require('node:path');
const { tmpdir } = require('node:os');
const { once } = require('node:events');
const { chromium } = require('playwright');
const directory = mkdtempSync(join(tmpdir(), 'joongi-connections-browser-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-B', '-m', 'tests.fixtures.managed_hub', directory],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'pipe'] },
);
let browser;
async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('Startup timeout')), 15000);
    child.stdout.once('data', (data) => {
      clearTimeout(timer);
      accept(JSON.parse(String(data)));
    });
    child.once('error', reject);
  });
  browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}),
    args: ['--no-sandbox'],
  });
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto(fixture.ui_url);
  await page.getByRole('heading', { name: '작업 공간', exact: true }).waitFor();
  await page.getByText('임시 저장소를 사용 중입니다.', { exact: false }).waitFor();
  await page.getByRole('button', { name: 'MCP 연결', exact: true }).click();
  await page.getByText('추천 MCP', { exact: true }).click();
  await page.getByRole('button', { name: 'Notion 등록 준비' }).click();
  assert.equal(await page.getByLabel('MCP 주소').inputValue(), 'https://mcp.notion.com/mcp');
  assert.equal(await page.getByLabel('고유 ID').inputValue(), 'notion');
  assert.equal(await page.locator('[data-connection="notion"]').count(), 0);
  await page.getByRole('button', { name: '취소', exact: true }).click();
  await page.getByText('MCP 설정 옮기기', { exact: true }).click();
  const file = {
    schema: 1,
    servers: [
      {
        id: 'portable',
        name: 'Portable',
        url: 'https://offline.example.invalid/mcp',
        auth: 'oauth',
        protocol_version: 'auto',
      },
    ],
  };
  await page.getByLabel('가져올 MCP 설정 파일').setInputFiles({
    name: 'settings.json',
    mimeType: 'application/json',
    buffer: Buffer.from(JSON.stringify(file)),
  });
  await page.getByText('주소와 인증 방식을 검토하세요.', { exact: false }).waitFor();
  assert.equal(await page.locator('[data-connection="portable"]').count(), 0);
  await page.getByRole('button', { name: '선택한 연결 가져오기' }).click();
  const portable = page.locator('[data-connection="portable"]');
  await portable.getByText('연결 꺼짐', { exact: true }).waitFor();
  await portable.getByRole('button', { name: '연결 켜기' }).click();
  await portable.getByRole('button', { name: '연결 확인' }).waitFor();
  const downloadEvent = page.waitForEvent('download');
  await page.getByRole('button', { name: '설정 내보내기' }).click();
  const download = await downloadEvent;
  const downloaded = join(directory, 'portable.json');
  await download.saveAs(downloaded);
  assert.deepEqual(JSON.parse(readFileSync(downloaded, 'utf8')), file);
  await page.setViewportSize({ width: 390, height: 900 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.screenshot({ path: join(directory, 'transfer-mobile.png'), fullPage: true });
  await page.setViewportSize({ width: 1440, height: 1000 });
  let policy = 'notify';
  await page.route('**/api/v1/updates', async (route) => {
    const body = route.request().postDataJSON() || {};
    policy = body.mode || policy;
    await route.fulfill({
      json: {
        mode: policy,
        current: 'a'.repeat(40),
        latest: 'b'.repeat(40),
        status: body.revision ? 'updated' : policy === 'pinned' ? 'pinned' : 'pending',
        agents: { claude: 'external_path', codex: 'managed' },
      },
    });
  });
  await page.getByRole('button', { name: '연결 설정', exact: true }).click();
  const updates = page.getByRole('region', { name: 'Hub 업데이트' });
  await updates.getByText('외부 연결 경로 제외').waitFor();
  if (process.env.UPDATE_SCREEN) {
    await page.setViewportSize({ width: 1080, height: 1080 });
    await updates.evaluate((node) => {
      node.style.margin = '24px';
      node.style.boxShadow = '0 0 0 20px #f5f7fc';
    });
    const box = await updates.boundingBox();
    await page.screenshot({
      path: process.env.UPDATE_SCREEN,
      fullPage: true,
      clip: {
        x: box.x - 18,
        y: box.y + (await page.evaluate(() => scrollY)) - 18,
        width: box.width + 36,
        height: box.height + 36,
      },
    });
    await page.setViewportSize({ width: 390, height: 900 });
  }
  await updates.getByLabel('업데이트 방식').selectOption('pinned');
  await updates.getByText(/현재 버전을 유지합니다/).waitFor();
  assert.equal(await updates.getByText('확인하고 업데이트').count(), 0);
  await updates.getByLabel('업데이트 방식').selectOption('manual');
  await updates.getByText('확인하고 업데이트').click();
  await updates.getByText(/새 버전이 적용됩니다/).waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));

  const mode = page.getByLabel('Hub 연결 방식');
  await mode.waitFor();
  assert.equal(await mode.inputValue(), 'stdio');
  assert(!(await page.getByLabel('HTTP Hub 주소').isVisible()));
  await mode.selectOption('hybrid');
  await page.getByLabel('HTTP Hub가 꺼져 있을 때').selectOption('error');
  await page.getByRole('button', { name: '연결 방식 저장', exact: true }).click();
  await page.getByText('연결 방식을 저장했습니다.', { exact: false }).waitFor();
  await page.waitForFunction(
    () =>
      document.querySelector('#connection-mode')?.value === 'hybrid' &&
      !document.querySelector('[data-preserve="connection-settings"]').dataset.dirty,
  );
  assert.equal(await page.getByLabel('HTTP Hub가 꺼져 있을 때').inputValue(), 'error');
  await page.getByRole('heading', { name: '내 에이전트에 등록', exact: true }).waitFor();
  await page
    .locator('[data-preserve="connection-settings"]')
    .getByLabel('codex', { exact: true })
    .check();
  await page.getByRole('button', { name: '에이전트 등록 계획 보기', exact: true }).click();
  await page.getByRole('button', { name: '에이전트 등록 적용', exact: true }).click();
  await page.getByText('에이전트에 연결을 등록했습니다.', { exact: false }).waitFor();
  assert(readFileSync(join(directory, 'home/.codex/config.toml'), 'utf8').includes('"hybrid"'));
  await mode.selectOption('http');
  await page.getByRole('button', { name: '연결 방식 저장', exact: true }).click();
  await page.waitForFunction(
    () =>
      document.querySelector('#connection-mode')?.value === 'http' &&
      !document.querySelector('[data-preserve="connection-settings"]').dataset.dirty,
  );
  await page
    .locator('[data-preserve="connection-settings"]')
    .getByLabel('codex', { exact: true })
    .check();
  await page.getByRole('button', { name: '에이전트 등록 계획 보기', exact: true }).click();
  await page.getByRole('button', { name: '에이전트 등록 적용', exact: true }).click();
  await page.getByText('에이전트에 연결을 등록했습니다.', { exact: false }).waitFor();
  assert(readFileSync(join(directory, 'home/.codex/config.toml'), 'utf8').includes('"http"'));
  await page.getByText('수동 연결 설정', { exact: true }).click();
  await page.getByLabel('설정을 볼 에이전트').selectOption('gemini');
  await page.locator('pre').filter({ hasText: 'command' }).waitFor();
  await page.screenshot({ path: join(directory, 'settings-desktop.png'), fullPage: true });
  // Register a project, then override the inherited HTTP setting with pure stdio.
  await page.evaluate(async (root) => {
    await window.api('/api/v1/projects', {
      method: 'POST',
      body: JSON.stringify({
        id: 'connection-project',
        root,
        common_skills: ['usual-korean'],
        common_servers: [],
      }),
    });
    await window.loadProjects();
  }, fixture.project);
  await page.getByLabel('작업 범위').selectOption('connection-project');
  await page.waitForFunction(
    () => document.querySelector('#page').dataset.profile === 'connection-project',
  );
  await page.getByLabel('공용 기본 설정 따르기', { exact: true }).uncheck();
  await mode.selectOption('stdio');
  await page.getByRole('button', { name: '연결 방식 저장', exact: true }).click();
  await page.waitForFunction(
    () =>
      document.querySelector('#connection-mode')?.value === 'stdio' &&
      !document.querySelector('[data-preserve="connection-settings"]').dataset.dirty,
  );
  await page
    .locator('[data-preserve="connection-settings"]')
    .getByLabel('claude', { exact: true })
    .check();
  await page.getByRole('button', { name: '에이전트 등록 계획 보기', exact: true }).click();
  await page.getByRole('button', { name: '에이전트 등록 적용', exact: true }).click();
  await page.getByText('에이전트에 연결을 등록했습니다.', { exact: false }).waitFor();
  const projectConfig = JSON.parse(readFileSync(join(fixture.project, '.mcp.json'), 'utf8'));
  assert(projectConfig.mcpServers['joongi-hub'].args.includes('connection-project'));
  assert(projectConfig.mcpServers['joongi-hub'].args.includes('stdio'));
  await page.getByText('수동 연결 설정', { exact: true }).click();
  await page.getByText('Windows 에이전트에서 WSL 사용', { exact: true }).click();
  await page.getByLabel('WSL 배포판 이름').fill('Ubuntu');
  await page.getByRole('button', { name: 'Windows용 WSL 연결 생성', exact: true }).click();
  await page.locator('pre').filter({ hasText: 'wsl.exe' }).waitFor();
  await page.setViewportSize({ width: 390, height: 900 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  await page.screenshot({ path: join(directory, 'settings-mobile.png'), fullPage: true });
  assert.deepEqual(errors, []);
  console.log(
    'Connection settings browser passed: stdio/hybrid/HTTP, fallback, global/project agent registration, native config, WSL output, mobile',
  );
}
main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    if (browser) await browser.close();
    if (child.exitCode === null) {
      const done = once(child, 'exit');
      child.kill('SIGINT');
      await done;
    }
    if (process.env.KEEP_CONNECTION_FIXTURE) console.log(`Connection screenshots: ${directory}`);
    else rmSync(directory, { recursive: true, force: true });
  });
