'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { once } = require('node:events');
const { chromium } = require('playwright');
const directory = mkdtempSync(join(tmpdir(), 'joongi-catalog-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-B', '-m', 'tests.fixtures.catalog_hub', directory],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'pipe'] },
);
let browser;
async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('startup timeout')), 15000);
    child.stdout.once('data', (data) => {
      clearTimeout(timer);
      accept(JSON.parse(String(data)));
    });
    child.once('error', reject);
  });
  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 1000 } });
  let probes = 0;
  page.on('request', (r) => {
    if (r.url().endsWith('/probe')) probes++;
  });
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto(fixture.ui_url);
  await page.getByRole('heading', { name: '작업 공간', exact: true }).waitFor();
  await page.locator('#search-toggle').click();
  const search = page.getByRole('region', { name: '통합 검색', exact: true });
  const input = search.getByRole('searchbox');
  async function find(query) {
    await input.fill(query);
    const response = page.waitForResponse((r) => r.url().includes('/api/v1/search?'));
    await search.getByRole('button', { name: '검색', exact: true }).click();
    await response;
    await search.locator('.item-row').first().waitFor();
  }
  for (const [kind, label] of [
    ['skill', '스킬'],
    ['server', 'MCP 서버'],
    ['tool', 'MCP 도구'],
  ]) {
    await search.getByLabel('통합 검색 종류').selectOption(kind);
    await find('');
    assert(
      (await search
        .locator('.badge')
        .filter({ hasText: new RegExp('^' + label + '$') })
        .count()) > 0,
    );
    assert((await search.locator('.item-row').count()) <= 5);
  }
  await search.getByLabel('통합 검색 종류').selectOption('all');
  await page.getByRole('button', { name: '스킬 라이브러리', exact: true }).click();
  assert(!(await input.isVisible()));
  await page.keyboard.press('Control+k');
  assert(await input.isVisible());
  await page.keyboard.press('Escape');
  assert(!(await input.isVisible()));
  await page.locator('#search-toggle').click();
  await find('로봇 알고리즘 도구');
  await search.getByRole('button', { name: '상세', exact: true }).first().click();
  await search.getByRole('button', { name: '지침 읽기 →' }).waitFor();
  assert(!/^null$/m.test(await search.innerText()));
  await find('hub_list_servers');
  await search.getByRole('button', { name: '상세', exact: true }).click();
  await search.getByRole('button', { name: 'MCP 연결 열기 →' }).click();
  await page.locator('[data-connection=sleeping]').waitFor();
  await page.locator('#search-toggle').click();
  await find('sleeping');
  await search.getByRole('button', { name: '상세', exact: true }).click();
  await search.getByRole('button', { name: '연결 관리 →' }).click();
  assert.equal(
    await page.locator('[data-connection=sleeping]').evaluate((n) => n === document.activeElement),
    true,
  );
  await page.locator('#search-toggle').click();
  assert.equal(probes, 0, 'Searching/selecting registration must not start a server');
  await search.getByLabel('통합 검색 종류').selectOption('tool');
  await find('app');
  await search
    .locator('.item-row')
    .filter({ hasText: 'catalog__app' })
    .getByRole('button', { name: '상세', exact: true })
    .click();
  await search.getByRole('button', { name: '도구 입력 열기 →', exact: true }).click();
  await page.getByRole('button', { name: 'App 열기', exact: true }).click();
  await page
    .frameLocator('.app-frame')
    .frameLocator('#mcp-origin-view')
    .getByText('App 연결됨', { exact: true })
    .waitFor();
  const frame = await page.locator('.app-frame').elementHandle();
  if (!(await input.isVisible())) await page.locator('#search-toggle').click();
  await find('echo');
  assert(
    await frame.evaluate((n) => n === document.querySelector('.app-frame')),
    'Search must preserve the active App iframe',
  );
  let releaseQuiet;
  const quietGate = new Promise((resolve) => (releaseQuiet = resolve));
  const quietHandler = async (route) => {
    if (new URL(route.request().url()).searchParams.get('q') !== 'quiet-race')
      return route.continue();
    await quietGate;
    await route.fulfill({
      json: [
        {
          kind: 'tool',
          name: 'catalog__echo',
          server: 'catalog',
          description: 'quiet refresh result',
        },
      ],
    });
  };
  await page.route('**/api/v1/search?*', quietHandler);
  await input.fill('quiet-race');
  const quietRequested = page.waitForRequest((r) => r.url().includes('q=quiet-race'));
  await search.getByRole('button', { name: '검색', exact: true }).click();
  await quietRequested;
  await page.evaluate(() => window.load({ quiet: true }));
  releaseQuiet();
  await search.getByText('catalog__echo', { exact: true }).waitFor();
  assert(
    await frame.evaluate((n) => n === document.querySelector('.app-frame')),
    'Task polling must not discard search or close the App',
  );
  await page.unroute('**/api/v1/search?*', quietHandler);
  await search.getByLabel('통합 검색 종류').selectOption('all');
  await input.fill('race');
  let release;
  const gate = new Promise((resolve) => (release = resolve));
  await page.route('**/api/v1/search?*', async (route) => {
    if (new URL(route.request().url()).searchParams.get('q') !== 'race') return route.continue();
    await gate;
    await route.fulfill({
      json: [
        {
          kind: 'server',
          name: 'OLD_SCOPE_MUST_NOT_APPEAR',
          server: 'sleeping',
          description: 'stale',
        },
      ],
    });
  });
  const requested = page.waitForRequest((r) => r.url().includes('q=race'));
  await search.getByRole('button', { name: '검색', exact: true }).click();
  await requested;
  await page.getByLabel('작업 범위', { exact: true }).selectOption('isolated');
  await page.locator('#page[data-profile=isolated]').waitFor();
  release();
  await page.waitForTimeout(100);
  assert.equal(await page.getByText('OLD_SCOPE_MUST_NOT_APPEAR', { exact: true }).count(), 0);
  const current = page.getByRole('region', { name: '통합 검색', exact: true });
  assert.equal(await current.getByRole('searchbox').inputValue(), '');
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    assert.equal(
      await page.locator('html').evaluate((n) => n.scrollWidth > innerWidth),
      false,
      'Catalog overflow ' + width,
    );
  }
  assert.deepEqual(errors, []);
  console.log(
    'Unified catalog: all kinds, every menu, unstarted registrations, App preservation, profile race and mobile passed.',
  );
}
main()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(async () => {
    if (browser) await browser.close();
    const ended = once(child, 'exit');
    child.kill('SIGTERM');
    await ended;
    rmSync(directory, { recursive: true, force: true });
  });
