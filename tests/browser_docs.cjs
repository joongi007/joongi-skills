'use strict';
const assert = require('node:assert/strict');
const { spawnSync } = require('node:child_process');
const { mkdtempSync, readFileSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve, sep } = require('node:path');
const { chromium } = require('playwright');

const directory = mkdtempSync(join(tmpdir(), 'joongi-docs-browser-'));
let browser;
async function main() {
  const output = join(directory, 'pages');
  const build = spawnSync(
    process.env.PYTHON || 'python3',
    [
      '-B',
      'scripts/build_pages.py',
      '--out',
      output,
      '--base-url',
      'https://pages.example/joongi-skills',
    ],
    { cwd: resolve(__dirname, '..'), encoding: 'utf8' },
  );
  assert.equal(build.status, 0, build.stderr);
  const diagrams = spawnSync(process.execPath, ['scripts/render_mermaid.mjs', output], {
    cwd: resolve(__dirname, '..'),
    encoding: 'utf8',
  });
  assert.equal(diagrams.status, 0, diagrams.stderr);
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ javaScriptEnabled: false });
  await context.route('https://pages.example/joongi-skills/**', (route) => {
    const name =
      decodeURIComponent(new URL(route.request().url()).pathname.slice('/joongi-skills/'.length)) ||
      'index.html';
    const file = resolve(output, name);
    if (!file.startsWith(resolve(output) + sep)) return route.fulfill({ status: 404, body: '' });
    try {
      const type = file.endsWith('.css')
        ? 'text/css'
        : file.endsWith('.html')
          ? 'text/html'
          : file.endsWith('.svg')
            ? 'image/svg+xml'
            : file.endsWith('.png')
              ? 'image/png'
              : 'application/octet-stream';
      return route.fulfill({ contentType: type, body: readFileSync(file) });
    } catch {
      return route.fulfill({ status: 404, body: '' });
    }
  });
  const page = await context.newPage();
  await page.setViewportSize({ width: 1440, height: 1000 });
  for (const path of [
    'index',
    'docs/start',
    'docs/mcp',
    'docs/toolkits',
    'docs/workspace',
    'docs/modules',
    'docs/secrets',
    'docs/install',
  ]) {
    await page.goto('https://pages.example/joongi-skills/' + path + '.html');
    const shot = page.locator('img[src*="screens/"]');
    assert.equal(
      await shot.count(),
      { index: 3, 'docs/workspace': 6, 'docs/secrets': 3, 'docs/start': 2 }[path] || 1,
      path,
    );
    if (path === 'docs/workspace') {
      await page.locator('img[src$="/queue.png"]').waitFor({ state: 'attached' });
      const guide = await page.locator('.document-sections').textContent();
      assert.match(guide, /11분 35초/);
      assert.match(guide, /대기 정책 기본값 복원/);
    }
    for (const img of await shot.all()) {
      await img.scrollIntoViewIfNeeded();
      await img.evaluate((node) => node.decode());
      assert(await img.evaluate((node) => node.naturalWidth > 0 && !!node.alt));
    }
    for (const width of [320, 768, 1440]) {
      await page.setViewportSize({ width, height: 1000 });
      assert(
        await shot.evaluateAll((images) =>
          images.every((img) => img.getBoundingClientRect().right <= innerWidth),
        ),
      );
    }
  }
  const setupHeading = '프로젝트를 한 번에 등록하고 실행하기';
  const setupHash = '#section-' + setupHeading.replaceAll(' ', '-');
  for (const [source, width] of [
    ['index', 1440],
    ['guide', 375],
    ['docs/tools', 320],
  ]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('https://pages.example/joongi-skills/' + source + '.html');
    const link = page.locator('a[href*="start.html#section-"]').filter({ hasText: /등록/ }).first();
    if (source === 'index' && process.env.JOONGI_SETUP_CAPTURE) {
      const block = page.locator('#project-setup');
      await block.scrollIntoViewIfNeeded();
      await block.locator('img').evaluate((img) => img.decode());
      await block.screenshot({ path: join(process.env.JOONGI_SETUP_CAPTURE, 'home.png') });
    }
    await link.click({ timeout: 3000 });
    await page.waitForURL((url) => decodeURIComponent(url.hash) === setupHash, { timeout: 3000 });
    const target = page.locator('[id="' + setupHash.slice(1) + '"]');
    const box = await target.boundingBox();
    assert(
      box && box.y < 800 && box.y >= -1,
      'First-launch guide should be visible from ' + source,
    );
    const image = page.locator('img[src*="project-setup.png"]');
    assert.equal(await image.count(), 1);
    assert((await image.locator('..').getAttribute('href'))?.endsWith('project-setup.png'));
    if (process.env.JOONGI_SETUP_CAPTURE)
      await page.screenshot({
        path: join(process.env.JOONGI_SETUP_CAPTURE, 'guide-' + width + '.png'),
      });
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('https://pages.example/joongi-skills/');
  const prompts = await page.locator('#first-use blockquote').allTextContents();
  assert.equal(prompts.length, 3);
  await page.locator('.hero a[href*="docs/start.html"]').click();
  await page.getByRole('heading', { name: 'Joongi Hub 시작하기', exact: true }).waitFor();
  const firstUse = page.locator('#section-설치하고-첫-연결-확인하기');
  assert(await firstUse.evaluate((heading) => heading.matches(':target')));
  const startText = await page.locator('.document-sections').textContent();
  for (const prompt of prompts) {
    assert(startText.includes(prompt.trim()), 'Missing first request in the guide: ' + prompt);
  }
  assert.match(startText, /대화창에 첫 요청/);
  assert.match(
    await page.locator('.document-sections').innerText(),
    /공용 목록을 비워도 키 선택은 바뀌지 않습니다/,
  );
  await page.goto('https://pages.example/joongi-skills/docs/reference.html');
  const image = page.locator('.mermaid-diagram img');
  await image.waitFor();
  assert(await image.evaluate((node) => node.complete && node.naturalWidth > 0));
  assert.equal(await page.locator('script').count(), 0, 'Document reader must not execute Mermaid');
  await page.goto('https://pages.example/joongi-skills/docs/start.html');
  const menu = page.getByRole('navigation', { name: '문서 탐색', exact: true });
  await menu.getByRole('link', { name: '설치·업데이트·제거', exact: true }).click();
  assert(page.url().endsWith('/docs/install.html'));
  assert.match(
    await page.locator('.document-sections').textContent(),
    /install --hub-only --dry-run/,
  );
  await page.locator('.page-toc > summary').click();
  await page
    .getByRole('navigation', { name: '본문 목차' })
    .getByRole('link', { name: 'Windows', exact: true })
    .click();
  assert(page.url().endsWith('#section-windows'));
  await page.locator('#section-windows').waitFor();
  const commands = page.locator('.document-sections pre');
  assert((await commands.count()) > 0);
  assert(await commands.evaluateAll((blocks) => blocks.every((block) => block.tabIndex === 0)));
  const flag = page
    .locator('.document-sections :is(p, li) > code')
    .filter({ hasText: /^--skill$/ })
    .first();
  await page.setViewportSize({ width: 320, height: 900 });
  assert.equal(
    await flag.evaluate((node) => node.getClientRects().length),
    1,
    'Keep short CLI flags on one line',
  );
  for (const width of [320, 390, 540, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('https://pages.example/joongi-skills/docs/secrets.html');
    const table = page.locator('table:has(th:nth-child(3))').first();
    assert.equal(await table.getByRole('columnheader').count(), 3);
    const cells = table.locator('tbody tr').first().getByRole('cell');
    assert.equal(await cells.nth(2).getAttribute('data-column'), '동작');
    const a = await cells.first().boundingBox();
    const b = await cells.nth(2).boundingBox();
    if (width <= 540) {
      assert(
        b.y >= a.y + a.height && b.x + b.width <= width,
        'Keep explanations below their labels',
      );
      assert(
        await page
          .locator('.table-scroll')
          .evaluateAll((nodes) => nodes.every((n) => n.scrollWidth <= n.clientWidth + 1)),
      );
    } else {
      assert(b.x > a.x && Math.abs(b.y - a.y) < 2, 'Keep desktop table alignment');
    }
  }
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto('https://pages.example/joongi-skills/docs/start.html');
    assert.equal(
      await page.locator('html').evaluate((el) => el.scrollWidth > innerWidth),
      false,
      'Document overflow at ' + width,
    );
    const title = await page.locator('main h1').boundingBox();
    const toc = await page.locator('.page-toc').boundingBox();
    assert(title.y < toc.y, 'Reader must show the title before the table of contents');
    assert(title.y < 300, 'Reader controls must not push the title below the first screen');
    if (width <= 900) {
      await page.locator('.document-menu > summary').click();
      await menu.getByRole('link', { name: 'Joongi Hub 시작하기', exact: true }).waitFor();
    }
  }
  await page.goto('https://pages.example/joongi-skills/docs/start.html');
  await page.evaluate(() => {
    const paragraph = document.createElement('p');
    paragraph.textContent =
      'Kubernetes를 사용하는 API 서버의 request_timeout_ms와 2026년 11월 30일 설정을 확인합니다. ' +
      'LongUnbrokenIdentifier'.repeat(20);
    const code = document.createElement('pre');
    code.textContent = 'example ' + 'x'.repeat(300);
    document.querySelector('.document-sections').append(paragraph, code);
  });
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    assert.equal(
      await page.locator('html').evaluate((el) => el.scrollWidth > innerWidth),
      false,
      'Mixed text/code must not overflow the page at ' + width,
    );
    assert(
      await page
        .locator('pre')
        .last()
        .evaluate((el) => el.scrollWidth > el.clientWidth),
      'Long code must retain its own horizontal scroll',
    );
  }
  await page.goto('https://pages.example/joongi-skills/');
  await page
    .getByRole('heading', { level: 1, name: /여러 AI 에이전트,\s*하나의 개발 환경/ })
    .waitFor();
  assert.match(
    await page.locator('#runtime-example .waiting').innerText(),
    /한 번에 하나만 실행할 수 있어 A가 끝날 때까지/,
  );
  assert.match(
    await page.locator('#runtime-example .scene-heading').innerText(),
    /가상 예시입니다.*내 PC에서 실행되지 않습니다/,
  );
  assert.equal(await page.locator('#next-step').isVisible(), false);
  await page.locator('label[for="demo-skills"]').click();
  assert.match(await page.locator('#skill-example').innerText(), /usual-korean/);
  await page.keyboard.press('ArrowRight');
  assert.match(
    await page.locator('#hub-example').innerText(),
    /추천 MCP.*Notion을 등록.*로그인.*연결 확인/s,
  );
  assert.deepEqual(await page.locator('main h2:visible').allTextContents(), [
    '설치했는데 Notion이 안 보인다면?',
    '설치할 기능을 고르세요',
    '첫 요청으로 확인하세요',
    '내 PC에서 여는 관리 화면',
  ]);
  assert(
    (await page.locator('#skills').innerText()).includes('외부 MCP 목록은 처음에 비어 있습니다.'),
  );
  assert.equal(await page.locator('main').getByText('hub_search', { exact: false }).count(), 0);
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    const originalScroll = await page.evaluate(() => scrollY);
    const origin = await page.locator('#install').boundingBox();
    for (const demo of ['runtime', 'skills', 'hub']) {
      await page.locator('label[for="demo-' + demo + '"]').click();
      const current = await page.locator('#install').boundingBox();
      const scroll = await page.evaluate(() => scrollY);
      assert(
        Math.abs(current.y + scroll - origin.y - originalScroll) < 1,
        'Changing demos shifted the install section',
      );
    }
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      'Home overflow at ' + width,
    );
  }
  await page.getByRole('link', { name: '스킬 요청 예시', exact: true }).click();
  await page.getByRole('heading', { name: '스킬 사용하기', exact: true }).waitFor();
  assert(decodeURIComponent(page.url()).endsWith('#section-요청-예시'));
  await page.goto('https://pages.example/joongi-skills/');
  await page
    .getByRole('navigation', { name: '사이트 메뉴' })
    .getByRole('link', { name: '문서 안내', exact: true })
    .click();
  await page.getByRole('heading', { name: 'Joongi Hub 문서', exact: true }).waitFor();
  const guide = page.locator('#guide-content');
  const topMenu = page.getByRole('navigation', { name: '사이트 메뉴' });
  assert.equal(await topMenu.locator('[aria-current="page"]').innerText(), '문서 안내');
  assert.equal(await guide.locator('#help a').count(), 3);
  assert(
    (await guide.locator('#details').boundingBox()).y <
      (await guide.locator('.examples').boundingBox()).y,
  );
  await guide.getByRole('link', { name: '에이전트에게 업데이트 맡기기', exact: true }).click();
  assert.equal(
    await page.locator(':target').getAttribute('id'),
    'section-에이전트에게-업데이트-맡기기',
  );
  await page.goto('https://pages.example/joongi-skills/guide.html');
  await guide.getByRole('link', { name: 'API 키와 비밀번호 관리', exact: true }).click();
  await page.getByRole('heading', { name: '개발용 키와 비밀번호 관리', exact: true }).waitFor();
  await page.goto('https://pages.example/joongi-skills/guide.html');
  await guide.locator('label[for="see-monitor"]').click();
  assert(await guide.locator('.show-monitor').isVisible());
  assert(!(await guide.locator('.show-search').isVisible()));
  await guide.getByRole('link', { name: '분야별 도구 검색', exact: true }).click();
  await page.getByRole('heading', { name: '분야별 도구 검색', exact: true }).waitFor();
  await page.goto('https://pages.example/joongi-skills/guide.html');
  await guide.getByRole('link', { name: '보안 도구 고르기', exact: true }).click();
  await page.getByRole('heading', { name: '보안 도구 고르기', exact: true }).waitFor();
  assert.equal(await page.locator(':target').getAttribute('id'), 'section-보안-도구-고르기');
  assert(await page.locator('a[href="https://github.com/gitleaks/gitleaks"]').isVisible());
  await page.goto('https://pages.example/joongi-skills/guide.html');
  await guide.getByRole('link', { name: '구성별 첫 사용', exact: true }).click();
  await page.getByRole('heading', { name: 'Joongi Hub 시작하기', exact: true }).waitFor();
  await page
    .getByRole('navigation', { name: '사이트 메뉴' })
    .getByRole('link', { name: 'MCP 목록', exact: true })
    .click();
  await page.getByRole('heading', { name: 'MCP 목록', exact: true }).waitFor();
  assert.equal(await topMenu.locator('[aria-current="page"]').innerText(), 'MCP 목록');
  assert.match(await page.locator('.document-intro').innerText(), /내 PC에 등록한 서버/);
  assert.equal(
    await page.locator('.document-sections code').filter({ hasText: /^hub_/ }).count(),
    30,
  );
  await page.getByRole('link', { name: 'Code Review Graph', exact: true }).first().click();
  assert(page.url().endsWith('#section-code-review-graph'));
  await page.getByRole('link', { name: 'Hub 연결 방법', exact: true }).click();
  await page.getByRole('heading', { name: 'MCP 연결과 승인', exact: true }).waitFor();
  assert(page.url().endsWith('#section-notion-mcp'));
  await page
    .getByRole('navigation', { name: '사이트 메뉴' })
    .getByRole('link', { name: '문서 안내', exact: true })
    .click();
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    assert.equal(
      await page.locator('html').evaluate((el) => el.scrollWidth > innerWidth),
      false,
      'Guide overflow at ' + width,
    );
  }
  await guide.getByRole('link', { name: 'Apps·Tasks·Prompts 지원 범위', exact: true }).click();
  await page.getByRole('heading', { name: 'Apps·Tasks·Prompts', exact: true }).waitFor();
  await page.goto('https://pages.example/joongi-skills/guide.html');
  await guide.getByRole('link', { name: '스킬별 용도와 요청 예시', exact: true }).click();
  await page.getByRole('heading', { name: '스킬 사용하기', exact: true }).waitFor();
  await page.goto('https://pages.example/joongi-skills/');
  await page.getByRole('link', { name: 'Codex Security 사용법', exact: true }).click();
  await page.getByRole('heading', { name: 'Codex Security를 사용할 때', exact: true }).waitFor();
  assert(
    (await page.locator('main').innerText()).includes(
      'CLI 설치와 서비스 접근 권한이 별도로 필요합니다',
    ),
  );
  const oldSkill = await page.goto(
    'https://pages.example/joongi-skills/read/skills/engineering-playbook/references/wsl-development.html',
  );
  assert.equal(oldSkill.status(), 404, 'Agent-only Markdown must not be published as a web page');
  await page.goto('https://pages.example/joongi-skills/read/docs/00-index.html');
  await page.waitForURL('**/docs/start.html');
  await page.goto('https://pages.example/joongi-skills/');
  await page.getByRole('link', { name: '브라우저 연결', exact: true }).click();
  await page.getByRole('heading', { name: '브라우저 연결', exact: true }).waitFor();
  assert(
    (await page.locator('main').innerText()).includes(
      '브라우저 준비와 등록은 사용할 때 따로 진행합니다',
    ),
  );
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 1000 });
    assert.equal(
      await page.locator('html').evaluate((el) => el.scrollWidth > innerWidth),
      false,
      'Browser guide overflow at ' + width,
    );
  }
  const production = join(directory, 'production');
  const taggedBuild = spawnSync(
    process.env.PYTHON || 'python3',
    [
      '-B',
      'scripts/build_pages.py',
      '--out',
      production,
      '--base-url',
      'https://joongi007.github.io/joongi-skills',
    ],
    { cwd: resolve(__dirname, '..'), encoding: 'utf8' },
  );
  assert.equal(taggedBuild.status, 0, taggedBuild.stderr);
  const tagged = await browser.newContext();
  let loads = 0,
    beacons = 0;
  await tagged.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.href === 'https://www.googletagmanager.com/gtm.js?id=GTM-MCHLMHRF') {
      loads++;
      return route.fulfill({
        contentType: 'text/javascript',
        body: "window.googleTagFixture=true;fetch('https://www.google-analytics.com/g/collect?fixture=1').then(()=>window.gaFixtureSent=true);",
      });
    }
    if (url.origin === 'https://www.google-analytics.com') {
      beacons++;
      return route.fulfill({ status: 204, headers: { 'access-control-allow-origin': '*' } });
    }
    if (url.origin !== 'https://joongi007.github.io' || !url.pathname.startsWith('/joongi-skills/'))
      return route.abort();
    const file = resolve(
      production,
      decodeURIComponent(url.pathname.slice('/joongi-skills/'.length)) || 'index.html',
    );
    if (!file.startsWith(resolve(production) + sep)) return route.abort();
    try {
      const contentType = file.endsWith('.css')
        ? 'text/css'
        : file.endsWith('.js')
          ? 'text/javascript'
          : file.endsWith('.html')
            ? 'text/html'
            : 'application/octet-stream';
      return route.fulfill({ contentType, body: readFileSync(file) });
    } catch {
      return route.fulfill({ status: 404, body: '' });
    }
  });
  const taggedPage = await tagged.newPage();
  const scriptErrors = [];
  taggedPage.on('pageerror', (e) => scriptErrors.push(e.message));
  for (const path of ['', 'docs/start.html', 'guide.html']) {
    await taggedPage.goto('https://joongi007.github.io/joongi-skills/' + path);
    await taggedPage.waitForFunction(
      () => window.googleTagFixture === true && window.gaFixtureSent === true,
    );
    assert(await taggedPage.evaluate(() => window.dataLayer.some((item) => item[0] === 'js')));
    assert.equal(await taggedPage.locator('script[src*="GTM-MCHLMHRF"]').count(), 1);
  }
  await taggedPage.evaluate(() => {
    const script = document.createElement('script');
    script.textContent = 'window.untrustedMarkdownScript=true';
    document.body.append(script);
  });
  assert.equal(
    await taggedPage.evaluate(() => window.untrustedMarkdownScript),
    undefined,
    'CSP must still block untrusted inline code',
  );
  assert.equal(loads, 3);
  assert.equal(beacons, 3, 'Document CSP must allow GA transport');
  assert.deepEqual(scriptErrors, []);
  await tagged.close();
  console.log(
    'Static documentation: no-JS navigation, mobile layout, production GTM initialization/GA transport and CSP injection rejection passed (all Google requests mocked).',
  );
}
main()
  .catch((error) => {
    console.error(error);
    process.exitCode = 1;
  })
  .finally(async () => {
    if (browser) await browser.close();
    rmSync(directory, { recursive: true, force: true });
  });
