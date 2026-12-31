/* Regressions from the UI audit. Every mutation uses a disposable Hub/home. */
'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { mkdtempSync, rmSync } = require('node:fs');
const { join, resolve } = require('node:path');
const { tmpdir } = require('node:os');
const { once } = require('node:events');
const { chromium } = require('playwright');
const directory = mkdtempSync(join(tmpdir(), 'joongi-ux-regression-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-m', 'tests.fixtures.managed_hub', directory],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'pipe'] },
);
let browser;
async function refresh(page, key) {
  const done = page.waitForResponse((response) => response.url().endsWith('/api/v1/state'));
  if (key) await page.keyboard.press(key);
  else await page.getByRole('button', { name: '새로고침 ↻', exact: true }).click();
  await done;
  await page.waitForFunction(() => !document.querySelector('#refresh').disabled);
}
async function checkHeaderNavigation(page) {
  const header = page.locator('header');
  const scope = header.getByRole('combobox', { name: '작업 범위', exact: true });
  const toggle = header.getByRole('button', { name: /^통합 검색/ });
  const reload = header.getByRole('button', { name: /새로고침/ });
  const search = page.getByRole('region', { name: '통합 검색', exact: true });
  const focused = (target) => target.evaluate((node) => node === document.activeElement);
  assert(await header.getByRole('heading', { name: '작업 공간', level: 1 }).isVisible());
  await scope.focus();
  await page.keyboard.press('Tab');
  assert(await focused(toggle));
  await page.keyboard.press('Enter');
  assert.equal(await toggle.getAttribute('aria-expanded'), 'true');
  assert(await focused(search.getByRole('searchbox')));
  await page.keyboard.press('Escape');
  assert(await search.isHidden());
  assert.equal(await toggle.getAttribute('aria-expanded'), 'false');
  assert(await focused(toggle));
  await page.keyboard.press('Tab');
  assert(await focused(reload));
  await refresh(page, 'Enter');
  assert(await focused(reload), 'Keyboard refresh should leave focus on the refresh button');
  await page.keyboard.press('Tab');
  assert(await focused(header.getByRole('button', { name: '에이전트 연결' })));
  await page.keyboard.press('Enter');
  assert(await header.getByRole('heading', { name: '연결 설정', level: 1 }).isVisible());
  assert.equal(await header.getByRole('button').count(), 2);
  await page.getByRole('button', { name: '작업 공간', exact: true }).click();
  // Open search before the state response arrives, without a timing dependency.
  await page.route(
    '**/api/v1/state',
    async (route) => {
      await page.keyboard.press('Control+k');
      await route.continue();
    },
    { times: 1 },
  );
  await reload.focus();
  await refresh(page, 'Enter');
  assert(
    await focused(search.getByRole('searchbox')),
    'Refresh should not steal focus from search',
  );
  await page.keyboard.press('Escape');
  await page.route(
    '**/api/v1/state',
    (route) => route.fulfill({ status: 503, json: { error: 'Test refresh unavailable' } }),
    { times: 1 },
  );
  const refreshError = page.getByRole('alert').filter({ hasText: 'Test refresh unavailable' });
  await refresh(page);
  assert(await refreshError.isVisible());
  await refresh(page);
  assert.equal(await page.locator('#hub-status').innerText(), '로컬에서 실행 중');
  assert(await refreshError.isHidden(), 'A successful refresh should clear the previous error');
}
async function checkMobileNavigation(page) {
  const desktop = page.viewportSize();
  const mobile = { width: 390, height: 660 };
  const menu = page.locator('#menu-all');
  const search = page.getByRole('searchbox', { name: '스킬·MCP·도구 통합 검색' });
  await page.setViewportSize(mobile);
  await menu.click();
  await page.keyboard.press('Control+k');
  assert(await page.locator('.nav').isHidden());
  assert(await search.evaluate((node) => node === document.activeElement));
  await page.keyboard.press('Escape');
  assert(await search.isHidden());
  assert(await menu.evaluate((node) => node === document.activeElement));

  await menu.click();
  await page.setViewportSize(desktop);
  await page.locator('#menu-all[aria-expanded="false"]').waitFor({ state: 'attached' });
  await page.setViewportSize(mobile);
  assert(await page.locator('.nav').isHidden());
  await menu.click();
  await page.getByRole('button', { name: '스킬 라이브러리', exact: true }).click();
  assert.match(await page.title(), /스킬 라이브러리/);
  assert.equal(await page.locator('#main:focus').count(), 1);
  const skill = page.locator('.skill-button').filter({ hasText: 'engineering-playbook' });
  await skill.focus();
  await page.keyboard.press('Enter');
  await page.locator('.markdown-body').waitFor();
  assert(
    await page.locator('#skill-heading').evaluate((node) => {
      const { top, bottom } = node.getBoundingClientRect();
      return node === document.activeElement && top >= 0 && bottom <= innerHeight;
    }),
    'Opening a skill must bring its heading into view below the stacked list',
  );
  const reference = page.getByLabel('참조 문서 선택');
  await reference.selectOption('references/frontend.md');
  await page.locator('.markdown-body').waitFor();
  assert(await reference.evaluate((node) => node === document.activeElement));
  await page.keyboard.press('Tab');
  assert.equal(await page.locator('#skill-content:focus').count(), 1);
  const position = await page.evaluate(() => window.scrollY);
  assert(position > 0);
  await page.keyboard.press('Control+k');
  await page.keyboard.press('Control+k');
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#skill-content:focus').count(), 1);
  assert.equal(await page.evaluate(() => window.scrollY), position);
  await page.getByRole('button', { name: '목록으로', exact: true }).click();
  assert(await page.locator('#skill-detail').isHidden());
  assert(await skill.evaluate((node) => node === document.activeElement));
  await page.locator('#skill-search').fill('디자인·UX');
  await page.getByRole('button', { name: /engineering-playbook/ }).waitFor({ state: 'hidden' });
  assert(await page.getByRole('button', { name: /applying-design-systems/ }).isVisible());
  await page.locator('#skill-search').fill('사용자 흐름');
  const flow = page.getByRole('button', { name: /designing-user-flows/ });
  await flow.waitFor();
  assert.match(await flow.innerText(), /가입 이탈/);
  await page.locator('#skill-search').fill('오류에서 돌아가기');
  await flow.waitFor();
  assert(await page.getByRole('button', { name: /engineering-playbook/ }).isHidden());
  await flow.press('Enter');
  await page.getByText('사용자 흐름 설계와 검토', { exact: true }).waitFor();
  await reference.selectOption('references/recovery.md');
  await page.getByText('오류에서 돌아가기', { exact: true }).waitFor();
  await page.getByRole('button', { name: '목록으로', exact: true }).click();
  assert(await flow.evaluate((node) => node === document.activeElement));
  await page.setViewportSize(desktop);
  await page.getByRole('button', { name: '작업 공간', exact: true }).click();
  await page.setViewportSize({ width: 667, height: 375 });
  await page.getByRole('button', { name: '읽기 →', exact: true }).first().click();
  assert.equal(await reference.inputValue(), 'SKILL.md');
  assert.equal(await page.locator('#skill-search').inputValue(), '');
  await page.locator('.markdown-body').waitFor();
  await page.getByRole('button', { name: '목록으로', exact: true }).click();
  assert(
    await page
      .locator('.skill-button')
      .first()
      .evaluate((node) => {
        const { top, bottom } = node.getBoundingClientRect();
        return node === document.activeElement && top >= -1 && bottom <= innerHeight + 1;
      }),
    'Returning to the list must show the whole selected skill in landscape',
  );
  await page.setViewportSize(desktop);
}
async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('Fixture startup timeout')), 15000);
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
  const browserProfilePage = await browser.newPage();
  await browserProfilePage.route('**/api/v1/state', async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    const server = data.servers.find((item) => item.id === 'protected');
    server.transport = 'stdio';
    server.sandbox = {
      backend: 'first-party-browser',
      browser_display: 'wayland',
      browser_origins: ['https://example.com'],
    };
    await route.fulfill({ response, json: data });
  });
  await browserProfilePage.goto(fixture.ui_url);
  await browserProfilePage.getByRole('button', { name: 'MCP 연결', exact: true }).click();
  await browserProfilePage.locator('.connection').first().waitFor();
  // Locate the browser-specific disclosure regardless of the fixture's display label.
  await browserProfilePage
    .getByText('Playwright 전용 컨테이너', { exact: false })
    .waitFor({ state: 'attached' });
  const browserSettings = browserProfilePage
    .locator('.connection')
    .filter({ has: browserProfilePage.getByText('Playwright 전용 컨테이너', { exact: false }) });
  await browserSettings.getByText('연결 설정', { exact: true }).click();
  await browserSettings.getByText('브라우저 허용 사이트와 경계', { exact: true }).click();
  assert(
    (await browserSettings.innerText()).includes('Wayland 화면 서비스·클립보드 신뢰 범위 추가'),
  );
  assert.equal(await browserSettings.locator('textarea').first().isDisabled(), true);
  await browserProfilePage.close();
  // The UI must describe the OS store actually reported by the backend.
  const storagePage = await browser.newPage();
  let selectedStorage;
  await storagePage.route('**/api/v1/state', async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    for (const server of data.servers) {
      if (server.id === 'protected')
        server.auth_status = { ...server.auth_status, storage: selectedStorage };
    }
    await route.fulfill({ response, json: data });
  });
  for (const [storage, expected] of [
    ['windows-dpapi', 'Windows DPAPI로 암호화한 파일에 저장합니다.'],
    ['wsl-windows-dpapi', 'Windows PowerShell을 통해 Windows DPAPI로 암호화한 파일에 저장합니다.'],
    [
      'macos-keychain',
      'macOS Keychain에 비밀 값을 저장하고 로컬 파일에는 항목 식별자만 기록합니다.',
    ],
    [
      'linux-secret-service',
      'Linux Secret Service의 로그인 키링에 비밀 값을 저장하고 로컬 파일에는 항목 식별자만 기록합니다.',
    ],
    [
      'unavailable',
      'OS 보안 저장 방식을 확인할 수 없습니다. 저장소 상태를 확인하세요. 평문 파일로 우회하지 않습니다.',
    ],
  ]) {
    selectedStorage = storage;
    const storageUrl = new URL(fixture.ui_url);
    storageUrl.searchParams.set('storage-check', storage);
    await storagePage.goto(storageUrl.href);
    await storagePage.getByRole('button', { name: 'MCP 연결', exact: true }).click();
    await storagePage.getByText('인증 · OAuth 브라우저 로그인', { exact: false }).click();
    await storagePage.getByLabel('protected 인증 방식', { exact: true }).selectOption('bearer');
    await storagePage.getByText('환경변수 대신 이 컴퓨터에 저장', { exact: true }).click();
    await storagePage.getByText(expected, { exact: true }).waitFor();
    assert(
      !(await storagePage.locator('#page').innerText()).includes(
        '소유자 전용 권한의 로컬 파일에 저장합니다.',
      ),
    );
  }
  await storagePage.close();
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.goto(fixture.ui_url);
  await page.getByRole('heading', { name: '작업 공간', exact: true }).waitFor();
  assert.equal(
    await page.locator('.intro-panel').count(),
    0,
    'Registered users should see operational state first',
  );
  assert(
    !(await page
      .locator('#page')
      .evaluate((node) =>
        [...node.childNodes].some(
          (child) => child.nodeType === Node.TEXT_NODE && /null|undefined/.test(child.textContent),
        ),
      )),
    'Conditional panels must not render placeholder text',
  );
  await checkHeaderNavigation(page);
  await checkMobileNavigation(page);
  await page.getByRole('button', { name: 'MCP 연결', exact: true }).click();
  await page.getByRole('heading', { level: 2, name: '인증 검증 서버', exact: true }).waitFor();
  await page.getByRole('link', { name: '본문으로 이동', exact: true }).focus();
  await page.keyboard.press('Enter');
  assert.equal(new URL(page.url()).hash, '#connections');
  assert.equal(await page.locator('#main:focus').count(), 1);
  assert.equal(
    await page.getByRole('button', { name: 'MCP 연결', exact: true }).getAttribute('aria-current'),
    'page',
  );
  await page.getByText('인증 · OAuth 브라우저 로그인', { exact: false }).click();
  await page.getByLabel('protected 인증 방식', { exact: true }).selectOption('bearer');
  assert(!(await page.getByRole('button', { name: '로그인 시작', exact: true }).isVisible()));
  await page.getByText('환경변수 대신 이 컴퓨터에 저장', { exact: true }).click();
  assert(await page.getByLabel('protected 비밀 값', { exact: true }).isDisabled());
  await page.getByLabel('토큰 환경변수', { exact: true }).fill('KEEP_THIS_DRAFT');
  await refresh(page);
  assert.equal(await page.getByLabel('protected 인증 방식').inputValue(), 'bearer');
  assert.equal(
    await page.getByLabel('토큰 환경변수', { exact: true }).inputValue(),
    'KEEP_THIS_DRAFT',
  );
  await page.getByRole('button', { name: '실행 작업', exact: true }).click();
  await page.getByRole('button', { name: 'MCP 연결', exact: true }).click();
  assert.equal(
    await page.getByLabel('토큰 환경변수', { exact: true }).inputValue(),
    'KEEP_THIS_DRAFT',
  );
  await page.getByRole('button', { name: '인증 설정 저장', exact: true }).click();
  await page.getByText('인증 설정을 저장했습니다.', { exact: true }).waitFor();
  // The credential field is enabled after saving. Secret drafts stay only in DOM memory.
  const secret = page.getByLabel('protected 비밀 값', { exact: true });
  if (!(await secret.isVisible()))
    await page.getByText('환경변수 대신 이 컴퓨터에 저장', { exact: true }).click();
  assert(await secret.isEnabled());
  await secret.fill('fake-local-draft-never-store');
  await refresh(page);
  assert.equal(await secret.inputValue(), 'fake-local-draft-never-store');
  assert(
    !(await page.evaluate(() =>
      JSON.stringify({ ...localStorage, ...sessionStorage }).includes('fake-local-draft'),
    )),
  );
  await page.getByRole('button', { name: '+ MCP 등록', exact: true }).click();
  await page.getByLabel('표시 이름', { exact: true }).fill('유지할 새 연결');
  await refresh(page);
  assert.equal(await page.getByLabel('표시 이름', { exact: true }).inputValue(), '유지할 새 연결');
  await page.getByRole('button', { name: '스킬 라이브러리', exact: true }).click();
  await page.getByRole('button', { name: /engineering-playbook/ }).click();
  await page.locator('.markdown-body h2').first().waitFor();
  assert((await page.locator('.markdown-body table').count()) > 0);
  await page.getByRole('button', { name: '원문 보기', exact: true }).click();
  assert(await page.locator('.document-body').isVisible());
  await page.getByRole('button', { name: '읽기 보기', exact: true }).click();
  const safety = await page.evaluate(() => {
    const calls = [];
    const content = window.JoongiMarkdown.render(
      '# 제목\n\n[참조](references/check.md) [위험](javascript:alert(1))\n\n<img src=x onerror="window.markdownExecuted=true">\n\n| A | B |\n| --- | --- |\n| 값 | 코드 |\n\n```html\n<script>window.markdownExecuted=true</script>\n```',
      { reference: (target) => calls.push(target) },
    );
    document.body.append(content);
    content.querySelector('button').click();
    const value = {
      scripts: content.querySelectorAll('script,img,iframe').length,
      unsafeLinks: [...content.querySelectorAll('a')].filter((a) => a.protocol === 'javascript:')
        .length,
      called: calls[0],
      tables: content.querySelectorAll('table').length,
      executed: !!window.markdownExecuted,
    };
    content.remove();
    return value;
  });
  assert.deepEqual(safety, {
    scripts: 0,
    unsafeLinks: 0,
    called: 'references/check.md',
    tables: 1,
    executed: false,
  });
  const desktop = page.viewportSize();
  await page.locator('#search-toggle').click();
  const search = page.locator('#universal-search').getByRole('searchbox');
  await search.fill('로봇 알고리즘 도구');
  await search.press('Enter');
  await page.locator('#universal-search .item-row').first().waitFor();
  await page.setViewportSize({ width: 390, height: 568 });
  await page.getByRole('button', { name: '설치 관리', exact: true }).click();
  const manager = page.locator('#skill-manager');
  const codex = manager.getByLabel('codex', { exact: true });
  await codex.waitFor();
  assert(
    await manager.locator('h2').evaluate((node) => {
      const { top, bottom } = node.getBoundingClientRect();
      return node === document.activeElement && top >= 0 && bottom <= innerHeight;
    }),
    'Installation management must open in view even with search results above it',
  );
  await page.keyboard.press('Tab');
  const close = manager.getByRole('button', { name: '닫기', exact: true });
  assert(await close.evaluate((node) => node === document.activeElement));
  await page.setViewportSize(desktop);
  await codex.check();
  await manager.getByRole('button', { name: '변경 계획 보기', exact: true }).click();
  await manager.getByRole('button', { name: '이 계획 적용', exact: true }).waitFor();
  await manager.getByLabel('engineering-playbook', { exact: true }).uncheck();
  assert.equal(await manager.getByRole('button', { name: '이 계획 적용', exact: true }).count(), 0);
  await manager.getByLabel('스킬 관리 작업', { exact: true }).selectOption('remove');
  assert.equal(await manager.getByRole('button', { name: '이 계획 적용', exact: true }).count(), 0);
  await refresh(page);
  assert.equal(await manager.getByLabel('스킬 관리 작업').inputValue(), 'remove');
  assert(!(await manager.getByLabel('engineering-playbook', { exact: true }).isChecked()));
  await manager.getByLabel('스킬 관리 작업').selectOption('install');
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  let started;
  const pending = new Promise((resolve) => {
    started = resolve;
  });
  await page.route('**/api/v1/skill-management/plan', async (route) => {
    const response = await route.fetch();
    started();
    await gate;
    await route.fulfill({ response });
  });
  await manager.getByRole('button', { name: '변경 계획 보기', exact: true }).click();
  await pending;
  await manager.getByLabel('usual-korean', { exact: true }).uncheck();
  const completed = page.waitForResponse((response) =>
    response.url().endsWith('/api/v1/skill-management/plan'),
  );
  release();
  await completed;
  await page.waitForFunction(
    () =>
      ![...document.querySelectorAll('button')].find((b) => b.textContent === '변경 계획 보기')
        .disabled,
  );
  assert.equal(
    await manager.getByRole('button', { name: '이 계획 적용', exact: true }).count(),
    0,
    'Late plan responses must not resurrect stale plans',
  );
  await page.unroute('**/api/v1/skill-management/plan');
  await page.setViewportSize({ width: 390, height: 900 });
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
  assert(await page.locator('.nav').isHidden());
  await page.locator('#menu-all').click();
  assert.equal(await page.locator('#menu-all').getAttribute('aria-expanded'), 'true');
  assert(await page.locator('.nav').evaluate((node) => node.scrollWidth <= node.clientWidth));
  const sizes = await page
    .locator('#refresh, .nav button, #skill-manager button')
    .evaluateAll((nodes) =>
      nodes
        .filter((n) => n.getBoundingClientRect().height)
        .map((n) => n.getBoundingClientRect().height),
    );
  assert(
    sizes.every((size) => size >= 44),
    `Small mobile targets: ${sizes}`,
  );
  await page.keyboard.press('Escape');
  assert(await page.locator('.nav').isHidden());
  assert.equal(await page.locator('#menu-all').getAttribute('aria-expanded'), 'false');
  await page.screenshot({ path: join(directory, 'mobile-ux.png'), fullPage: true });
  // Scope failure must never repopulate the screen from the previous catalog.
  await page.evaluate(async (root) => {
    await window.api('/api/v1/projects', {
      method: 'POST',
      body: JSON.stringify({ id: 'empty-ux', root, common_skills: [], common_servers: [] }),
    });
    await window.loadProjects();
  }, fixture.project);
  await page.route('**/api/v1/state', (route) =>
    route.request().headers()['x-hub-profile'] === 'empty-ux'
      ? route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: JSON.stringify({ error: 'Test scope unavailable' }),
        })
      : route.continue(),
  );
  await page.getByLabel('작업 범위', { exact: true }).selectOption('empty-ux');
  await page
    .getByRole('heading', { name: '작업 공간을 불러올 수 없습니다', exact: true })
    .waitFor();
  assert(await page.getByRole('button', { name: /^통합 검색/ }).isDisabled());
  assert(await page.getByRole('button', { name: '설치 관리', exact: true }).isHidden());
  await page.locator('#menu-all').click();
  await page.getByRole('button', { name: '스킬 라이브러리', exact: true }).click();
  assert.equal(await page.locator('.skill-button').count(), 0);
  assert.equal(await page.getByLabel('protected 비밀 값').count(), 0);
  await page.unroute('**/api/v1/state');
  await page.getByRole('button', { name: '다시 연결', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('#page').dataset.profile === 'empty-ux');
  assert.equal(await page.locator('.skill-button').count(), 0);
  assert(await page.getByRole('button', { name: /^통합 검색/ }).isEnabled());
  assert(await page.getByRole('button', { name: '설치 관리', exact: true }).isVisible());
  await page.getByLabel('작업 범위').selectOption('global');
  await page.waitForFunction(() => document.querySelector('#page').dataset.profile === 'global');
  await page.locator('#menu-all').click();
  await page.getByRole('button', { name: '프로젝트 범위', exact: true }).click();
  const addProject = page.getByRole('button', { name: '+ 프로젝트', exact: true });
  await addProject.click();
  await page.getByLabel('이름', { exact: true }).fill('유지할 프로젝트');
  await refresh(page);
  assert.equal(await page.getByLabel('이름', { exact: true }).inputValue(), '유지할 프로젝트');
  const catalog = '**/api/v1/project-setup/catalog';
  const form = page.locator('#project-form form');
  await page.route(
    catalog,
    async (route) => {
      await form.getByRole('button', { name: '닫기', exact: true }).click();
      await route.continue();
    },
    { times: 1 },
  );
  const loaded = page.waitForResponse(catalog);
  await addProject.click();
  const response = await loaded;
  assert(response.ok());
  await response.finished();
  assert(await form.isHidden(), 'Late catalog data must not reopen a closed form');
  const startup = await browser.newPage();
  await startup.route('**/api/v1/projects', (route) =>
    route.fulfill({
      status: 503,
      contentType: 'application/json',
      body: JSON.stringify({ error: 'Test projects unavailable' }),
    }),
  );
  await startup.goto(fixture.ui_url);
  await startup
    .getByRole('heading', { name: '작업 공간을 불러올 수 없습니다', exact: true })
    .waitFor();
  const startupError = startup.getByRole('alert').filter({ hasText: 'Test projects unavailable' });
  assert(await startupError.isVisible());
  assert.equal(await startup.locator('.loading-line').count(), 0);
  await startup.unroute('**/api/v1/projects');
  await startup.getByRole('button', { name: '다시 연결', exact: true }).focus();
  await startup.keyboard.press('Enter');
  await startup.getByRole('heading', { name: '작업 공간', exact: true }).waitFor();
  assert(await startupError.isHidden(), 'Retry should clear the startup error');
  assert.equal(await startup.locator('#main:focus').count(), 1, 'Retry should focus the new page');
  assert.deepEqual(errors, []);
  console.log(
    'UI/UX regressions passed: plan invalidation/races, scope failure/retry, drafts, auth actions, safe Markdown, operational overview, mobile targets, keyboard navigation and search return',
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
    if (process.env.KEEP_UX_FIXTURE) console.log(`UX screenshots: ${directory}`);
    else rmSync(directory, { recursive: true, force: true });
  });
