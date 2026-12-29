/* Measure rendered Hub content, including long names, at desktop and compact widths. */
'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdirSync, mkdtempSync, rmSync } = require('node:fs');
const { tmpdir } = require('node:os');
const { join, resolve } = require('node:path');
const { chromium } = require('playwright');

const directory = mkdtempSync(join(tmpdir(), 'joongi-layout-'));
const child = spawn(
  process.env.PYTHON || 'python3',
  ['-B', '-m', 'tests.fixtures.managed_hub', directory, 'workspace'],
  { cwd: resolve(__dirname, '..'), stdio: ['ignore', 'pipe', 'inherit'] },
);
let browser;

// Check the panels so a long table or code sample can still scroll inside its own container.
async function measure() {
  await document.fonts.ready;
  window.scrollTo(0, 0);
  const issues = [];
  const box = (selector) => document.querySelector(selector).getBoundingClientRect();
  const width = document.documentElement.clientWidth;
  const groups = [
    '#main-menu',
    'header',
    '.page-controls',
    '.hub-search-form',
    '.summary-line',
    '.split-overview',
    '.skill-layout',
    '.detail-header',
    '.connection-head',
    '.connection-actions',
    '.form-grid',
    '.resource-overview',
  ].join(',');
  for (const node of document.querySelectorAll(`html, main, #page, #skill-content, ${groups}`)) {
    if (!node.clientWidth) continue;
    const name = node.id || node.className || node.localName;
    const excess = node.scrollWidth - node.clientWidth;
    if (excess > 1) issues.push(`${name} overflows by ${excess}px`);
    if (!node.matches(groups)) continue;
    const boxes = [...node.children].map((el) => el.getBoundingClientRect());
    for (const [i, a] of boxes.entries()) {
      for (const b of boxes.slice(i + 1)) {
        if (
          Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
          Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1
        )
          issues.push(`${name} has overlapping children`);
      }
    }
  }
  const header = document.querySelector('header');
  const heading = box('header h1');
  const description = box('header p');
  const page = document.querySelector('#page');
  const content = page.getBoundingClientRect();
  const search = document.querySelector('#universal-search');
  const first = search.hidden ? content : search.getBoundingClientRect();
  const spacing = first.top - header.getBoundingClientRect().bottom;
  if (spacing < 8 || spacing > 40 || (!search.hidden && first.bottom > content.top))
    issues.push(`header, search and content not separated (header gap ${spacing}px)`);
  if (
    !description.height ||
    Math.abs(heading.left - content.left) > 1 ||
    description.top < heading.bottom - 1
  )
    issues.push('title and description do not lead the content');
  // Transparent elements share the surface painted by their nearest opaque ancestor.
  function background(node) {
    const color = getComputedStyle(node).backgroundColor;
    return color === 'rgba(0, 0, 0, 0)' && node.parentElement
      ? background(node.parentElement)
      : color;
  }
  if (background(header) !== background(page)) issues.push('header has a separate background');
  const controls = [...header.querySelectorAll('select, button')];
  const [scope, toggle, , action] = controls;
  // Measure just the text. The label box may also contain the select.
  const label = scope.labels[0];
  const text = document.createRange();
  text.selectNodeContents(label);
  if (label.contains(scope)) text.setEndBefore(scope);
  const caption = text.getBoundingClientRect();
  if (text.toString().trim() !== '작업 범위' || !caption.width || !caption.height)
    issues.push('missing visible scope label');
  const boxes = controls.map((control) => control.getBoundingClientRect());
  if (boxes.some((rect) => rect.height < 44)) issues.push('a header control is shorter than 44px');
  if (width >= 1280) {
    const center = (rect) => rect.top + rect.height / 2;
    const row = [caption, ...boxes];
    if (heading.top > 56 || Math.abs(center(heading) - center(boxes[0])) > 8)
      issues.push('title and controls are on separate lines');
    if (row.some((rect) => Math.abs(center(rect) - center(boxes[0])) > 2))
      issues.push('scope label and controls are not vertically aligned');
    if (
      caption.left < Math.max(heading.right, description.right) ||
      boxes.some((rect, index) => rect.left <= row[index].right) ||
      Math.abs(boxes.at(-1).right - content.right) > 1
    )
      issues.push('header controls are not arranged in order at the right edge');
    if (!toggle.querySelector('kbd')?.offsetWidth) issues.push('missing search shortcut');
    if (action) {
      const divider = getComputedStyle(action.parentElement, '::before');
      if (
        divider.content === 'none' ||
        divider.display === 'none' ||
        !parseFloat(divider.borderLeftWidth) ||
        !parseFloat(divider.height)
      )
        issues.push('missing divider between refresh and page action');
    }
    // The menu and content should stay together as the outer margins grow.
    const nav = box('#main-menu');
    const gap = heading.left - nav.right;
    if (!nav.width || gap < 0 || gap > nav.width)
      issues.push(`menu to heading gap is ${Math.round(gap)}px`);
    const rightMargin = width - content.right;
    if (Math.abs(nav.left - rightMargin) > nav.width) issues.push('unbalanced outer margins');
    else if (width >= 2560 && Math.min(nav.left, rightMargin) < gap)
      issues.push('content stretches to the edges of an ultrawide screen');
    if (document.querySelector('#skill-content')) {
      const list = box('#skill-list');
      const detail = box('#skill-content');
      if (detail.left < list.right || detail.width < list.width)
        issues.push('the skill document needs room alongside the list');
    }
  }
  for (const control of [...controls, ...document.querySelectorAll('.connection-head button')]) {
    control.scrollIntoView({ block: 'nearest' });
    const { x, y, width, height } = control.getBoundingClientRect();
    if (!control.contains(document.elementFromPoint(x + width / 2, y + height / 2)))
      issues.push(`${control.id || control.textContent} is covered or off screen`);
  }
  return issues;
}

async function checkWidths(page, failures, view) {
  for (const width of [
    320, 390, 680, 681, 720, 721, 768, 1000, 1001, 1050, 1051, 1280, 1440, 1920, 2560, 3840,
  ]) {
    const height = width >= 1920 ? (width * 9) / 16 : 900;
    await page.setViewportSize({ width, height });
    const issues = await page.evaluate(measure);
    if (issues.length) failures.push(`${view} at ${width}px: ${issues.join(', ')}`);
  }
}

async function checkCatalogStart(page, failures) {
  const covered = await page.locator('.catalog-settings-editor').evaluate((editor) => {
    window.scrollTo(0, 0);
    const bar = editor.querySelector('.catalog-settings-actions').getBoundingClientRect();
    return [...editor.querySelectorAll('summary, select')].some((control) => {
      const rect = control.getBoundingClientRect();
      return (
        Math.min(rect.right, bar.right) > Math.max(rect.left, bar.left) &&
        Math.min(rect.bottom, bar.bottom, innerHeight) > Math.max(rect.top, bar.top)
      );
    });
  });
  if (covered)
    failures.push(`catalog at ${page.viewportSize().width}px: save bar covers a control on entry`);
}

async function checkCatalogFocus(page, failures, edit) {
  const editor = page.locator('.catalog-settings-editor');
  const limit = await editor.locator('input, select, button, summary').count();
  await page.evaluate(() => window.scrollTo(0, 0));
  const first = editor.getByRole('checkbox').first();
  await first.focus();
  if (edit) {
    const checked = await first.isChecked();
    await first.press('Space');
    assert.notEqual(await first.isChecked(), checked);
  }
  // Let Tab perform the scrolling. Explicitly scrolling the target masks a covering save bar.
  for (let i = 0; i < limit; i++) {
    await page.keyboard.press('Tab');
    const { visible, done, name } = await page.evaluate(() => {
      const node = document.activeElement;
      if (!node.closest('.catalog-settings-editor')) return {};
      const { x, y, width, height } = node.getBoundingClientRect();
      return {
        visible: node.contains(document.elementFromPoint(x + width / 2, y + height / 2)),
        done: node.matches('.catalog-settings-actions button'),
        name: node.innerText || node.getAttribute('aria-label') || node.localName,
      };
    });
    if (!name) break;
    if (!visible)
      failures.push(`catalog at ${page.viewportSize().width}px: focus hidden on ${name}`);
    if (done) return;
  }
  failures.push(`catalog at ${page.viewportSize().width}px: Tab did not reach the save controls`);
}

async function main() {
  const fixture = await new Promise((accept, reject) => {
    const timer = setTimeout(() => reject(Error('Layout fixture startup timeout')), 15000);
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
  const page = await browser.newPage({ reducedMotion: 'reduce' });
  const failures = [];
  page.on('pageerror', (error) => failures.push(error.message));
  await page.goto(fixture.ui_url);
  await page.locator('#page[data-profile="global"]').waitFor();
  const name =
    'InternalDeploymentManagementProductionServiceOperationsContinuousIntegrationWorkflowPreview';
  const root = join(fixture.project, name);
  mkdirSync(root);
  await page.evaluate(
    async ({ name, root }) => {
      await window.api('/api/v1/projects', {
        method: 'POST',
        body: JSON.stringify({ id: 'layout', name, root, common_skills: [], common_servers: [] }),
      });
      const { servers } = await window.api('/api/v1/state');
      await window.api('/api/v1/servers/new', {
        method: 'POST',
        body: JSON.stringify({
          id: 'layout',
          name,
          transport: 'http',
          url: servers[0].url + '/' + name,
        }),
      });
    },
    { name, root },
  );
  await page.reload();
  await page.locator('#page[data-profile="global"]').waitFor();
  const header = page.locator('header');
  assert.equal(await header.count(), 1);
  assert.equal(
    await page.getByText('개인 작업 공간', { exact: true }).count(),
    0,
    'duplicate breadcrumb',
  );
  assert.equal(await page.getByRole('heading', { level: 1 }).count(), 1);
  const scope = header.getByRole('combobox', { name: '작업 범위', exact: true });
  assert.equal(await scope.count(), 1);
  for (const [view, ready, action] of [
    ['overview', '#universal-search .catalog-results .item-row', '에이전트 연결'],
    ['skills', '#skill-content .markdown-body table', '설치 관리'],
    ['connections', '[data-connection="layout"]', '+ MCP 등록'],
    ['projects', '#project-root', '+ 프로젝트'],
    ['tasks', '#workspace-live .resource-overview', '프로젝트 선택'],
    ['context', '#page select'],
    ['settings', '#connection-mode'],
    ['secrets', '.vault-view .vault-section'],
    ['catalog', '.catalog-settings-actions button', '변경 취소·다시 읽기'],
    ['compatibility', '#page table'],
  ]) {
    const menu = page.locator(`#main-menu [data-view="${view}"]`);
    await menu.click();
    assert.equal(
      await header.getByRole('heading', { level: 1 }).innerText(),
      await menu.innerText(),
    );
    assert.equal(await header.getByRole('button').count(), action ? 3 : 2, view);
    if (action) assert(await header.getByRole('button', { name: action, exact: true }).isVisible());
    if (view === 'overview') {
      await page.locator('#search-toggle').click();
      const search = page.locator('#universal-search').getByRole('searchbox');
      await search.fill('layout');
      await search.press('Enter');
    }
    if (view === 'skills')
      await page.locator('#skill-list button').filter({ hasText: 'engineering-playbook' }).click();
    if (view === 'projects')
      await page
        .locator('#registered-projects section')
        .filter({ hasText: name })
        .getByRole('button')
        .first()
        .click();
    if (view === 'connections')
      await page.locator('[data-disclosure="settings:layout"] > summary').click();
    if (view === 'settings') await page.locator('#connection-mode').selectOption('hybrid');
    await page.locator(ready).first().waitFor();
    await checkWidths(page, failures, view);
    if (view === 'catalog') {
      for (const [width, height] of [
        [768, 1024],
        [1536, 864],
      ]) {
        await page.setViewportSize({ width, height });
        await checkCatalogStart(page, failures);
      }
      await page.setViewportSize({ width: 1366, height: 768 });
      await checkCatalogFocus(page, failures, false);
      await page.setViewportSize({ width: 1536, height: 864 });
      await checkCatalogFocus(page, failures, true);
    }
  }
  await page.getByRole('button', { name: '작업 공간', exact: true }).click();
  await scope.selectOption('layout');
  await page.locator('#page[data-profile="layout"]').waitFor();
  assert((await scope.locator('option:checked').innerText()).includes(name));
  await checkWidths(page, failures, 'long project');
  assert.deepEqual(failures, []);
  console.log(
    'Hub layout passed: populated views, long names, controls and reading panes at 320–3840px.',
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
    rmSync(directory, { recursive: true, force: true });
  });
