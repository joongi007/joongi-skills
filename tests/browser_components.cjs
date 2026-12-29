'use strict';
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const { mkdtempSync, rmSync, readFileSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { chromium } = require('playwright');
const python = process.env.PYTHON || 'python3';

async function check(browser, mode) {
  const directory = mkdtempSync(
    join(process.env.JOONGI_TEST_WORKSPACE_TEMP_ROOT || tmpdir(), 'joongi-views-'),
  );
  const child = spawn(python, ['-B', '-m', 'tests.fixtures.selectable_hub', directory, mode], {
    stdio: ['ignore', 'pipe', 'inherit'],
  });
  let page;
  try {
    const fixture = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(Error('No fixture')), 15000);
      child.stdout.once('data', (data) => {
        clearTimeout(timer);
        resolve(JSON.parse(String(data)));
      });
      child.once('error', reject);
    });
    page = await browser.newPage({ viewport: { width: 1360, height: 1130 } });
    page.setDefaultTimeout(8500);
    const errors = [];
    page.on('pageerror', (e) => errors.push(e.message));
    page.on('response', (r) => {
      if (r.status() >= 400) errors.push(new URL(r.url()).pathname + ' ' + r.status());
    });
    const click = (text) => page.getByRole('button', { name: text, exact: true }).click();
    const shows = async (text) => page.getByText(text, { exact: false }).first().waitFor();
    const capture = async (name) => {
      await page.evaluate(() => document.fonts.ready);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
      if (process.env.COMPONENT_CAPTURE)
        await page.screenshot({ path: join(process.env.COMPONENT_CAPTURE, name + '.png') });
    };
    await page.goto(fixture.ui_url);
    await shows('로컬에서 실행 중');
    if (mode === 'runtime') {
      await shows('storefront / web');
      await shows('db → api → test');
      await shows('127.0.0.1:31421');
      await shows('227');
      await shows('동시 실행 한도에 도달했습니다.');
      await shows('시작 시각은 정해지지 않았습니다.');
      await shows('0.5코어');
      assert.equal(await page.locator('.nav [data-view]:visible').count(), 3);
      assert(await page.locator('#search-toggle').isHidden());
      assert.equal(await page.locator('#mcp-task-list').count(), 0);
      await capture('runtime');
      await page.setViewportSize({ width: 390, height: 844 });
      await capture('runtime-small');
      const header = page.locator('header');
      assert(await header.getByRole('heading', { name: '실행 작업', level: 1 }).isVisible());
      await header.getByRole('combobox', { name: '작업 범위' }).focus();
      await page.keyboard.press('Tab');
      const refresh = header.getByRole('button', { name: /새로고침/ });
      assert(await refresh.evaluate((node) => node === document.activeElement));
      await page.keyboard.press('Control+k');
      assert(await page.getByRole('region', { name: '통합 검색' }).isHidden());
      for (const width of [320, 390]) {
        await page.setViewportSize({ width, height: 844 });
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
        for (const [jump, action] of [
          ['주소 보기', '주소 복사'],
          ['실행 중인 작업 보기', '환경 중지'],
          ['대기 작업 보기', '작업 취소'],
        ]) {
          const shortcut = page.getByRole('button', { name: new RegExp(jump) });
          await shortcut.click();
          const control = page.locator('[data-job]:focus').getByRole('button', { name: action });
          await control.waitFor();
          await page.waitForFunction(
            (label) =>
              Array.from(document.querySelectorAll('[data-job]:focus button')).some((node) => {
                const box = node.getBoundingClientRect();
                return node.innerText === label && box.top >= 0 && box.bottom <= innerHeight;
              }),
            action,
          );
        }
      }
      await page.setViewportSize({ width: 1360, height: 1130 });
      const current = '**/api/v1/state*';
      const updated = async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        const runs = json.workspace_runs;
        runs.policy.quick_slot = false;
        const check = runs.jobs.find((row) => row.state === 'running');
        Object.assign(check, { quick_slot: true, name: 'last-check' });
        await route.fulfill({ response, json });
      };
      await page.route(current, updated);
      await page.locator('#refresh').click();
      await page.locator('.job-wait-summary').filter({ hasText: 'last-check' }).waitFor();
      await page.unroute(current, updated);
      await click('프로젝트 범위');
      await click('+ 프로젝트');
      await page.locator('#project-root').fill(fixture.root);
      await click('범위 저장');
      await shows('프로젝트 범위를 저장했습니다');
      await page.locator('#profile-select').selectOption('checkout');
      await click('실행 작업');
      await page.getByText('설정과 제안', { exact: true }).click();
      await page.getByLabel('구성 이름').fill('dev');
      await page.getByLabel('로컬 이미지').fill('dev:local');
      await click('설정 저장');
      const choice = page.getByLabel('실행 구성', { exact: true });
      await choice.locator('option[value="dev"]').waitFor({ state: 'attached' });
      await page.getByText('설정과 제안', { exact: true }).click();
      await page.getByLabel('구성 이름').fill('integrate');
      await page.getByLabel('작업 종류').selectOption('suite');
      await page.getByLabel('로컬 이미지').fill('check:local');
      for (const key of ['DB', 'API']) {
        await page.getByLabel(key + ' 이미지').fill(key.toLowerCase() + ':local');
        await page.getByLabel(key + ' 준비 확인 명령').fill('["/app/ready"]');
      }
      await click('설정 저장');
      await shows('설정을 저장했습니다.');
      await choice.locator('option[value="integrate"]').waitFor({ state: 'attached' });
      assert.equal(await choice.inputValue(), 'integrate');
      await shows('db → api → test');
      await click('실행 요청');
      await shows('checkout / integrate');
      const job = await page
        .locator('[data-job]')
        .filter({ hasText: 'checkout / integrate' })
        .getAttribute('data-job');
      const cli = (...args) =>
        JSON.parse(
          execFileSync(
            python,
            [
              '-B',
              '-m',
              'joongi_hub',
              'workspace',
              '--state-dir',
              join(directory, 'state'),
              ...args,
            ],
            { encoding: 'utf8' },
          ),
        );
      assert.equal(cli('status', '--project', 'checkout', '--id', job).state, 'queued');
      const status = async () => {
        const response = await fetch(fixture.url + '/mcp/projects/checkout', {
          method: 'POST',
          headers: {
            Authorization: 'Bearer ' + fixture.token,
            'Content-Type': 'application/json',
            Accept: 'application/json, text/event-stream',
          },
          body: JSON.stringify({
            jsonrpc: '2.0',
            id: 1,
            method: 'tools/call',
            params: {
              name: 'hub_workspace_status',
              arguments: { id: job },
              _meta: { 'io.modelcontextprotocol/protocolVersion': '2026-07-28' },
            },
          }),
        });
        assert.equal(response.status, 200);
        const data = await response.json();
        assert(!data.error, JSON.stringify(data.error));
        return JSON.parse(data.result.content[0].text);
      };
      assert.deepEqual((await status()).steps, ['db', 'api', 'test']);
      cli('stop', job);
      await page.locator('#refresh').click();
      await page
        .locator('[data-job="' + job + '"]')
        .getByText('취소됨', { exact: true })
        .waitFor();
      assert.equal((await status()).state, 'cancelled');
      await page.locator('#profile-select').selectOption('global');
      await page.getByText('설정과 제안', { exact: true }).click();
      const extra = page.getByLabel('짧은 검사 한 자리 추가');
      await extra.check();
      await page.getByLabel('전체 동시 작업').fill('2');
      assert(!(await extra.isChecked()));
      await click('설정 저장');
      await shows('설정을 저장했습니다.');
      assert.equal(cli('capacity').policy.quick_slot, false);
      assert(
        readFileSync(join(directory, 'state', 'projects.json'), 'utf8').includes('team-guide'),
      );
    } else {
      await click('실행 작업');
      await page.locator('#mcp-task-list').waitFor();
      assert.equal(await page.locator('.workspace-panel').count(), 0);
      await capture('hub-only');
      await click('프로젝트 범위');
      await click('+ 프로젝트');
      await page.locator('#project-root').waitFor();
    }
    await click('연결 설정');
    await page.getByLabel('Hub 연결 방식').waitFor();
    assert.deepEqual(errors, []);
  } finally {
    await page?.close();
    if (child.exitCode === null) {
      child.kill();
      await once(child, 'exit');
    }
    rmSync(directory, { recursive: true, force: true });
  }
}
async function main() {
  const browser = await chromium.launch({
    headless: true,
    ...(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {}),
    args: ['--no-sandbox'],
  });
  try {
    for (const mode of ['runtime', 'hub']) await check(browser, mode);
  } finally {
    await browser.close();
  }
  console.log('Component-specific UI, CLI and MCP controls passed.');
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
