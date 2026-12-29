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
    '.topbar-right',
    '.hub-search-form',
    '.page-title',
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
  const toolbar = ['profile-select', 'search-toggle', 'refresh'].map((id) =>
    document.getElementById(id),
  );
  const actions = document.querySelectorAll('.page-title button, .connection-head button');
  for (const control of [...toolbar, ...actions]) {
    control.scrollIntoView({ block: 'nearest' });
    const { x, y, width, height } = control.getBoundingClientRect();
    if (!control.contains(document.elementFromPoint(x + width / 2, y + height / 2)))
      issues.push(`${control.id || control.textContent} is covered or off screen`);
  }
  if (width >= 1280) {
    // The menu and content should stay together as the outer margins grow.
    const nav = box('#main-menu');
    const heading = box('#page h1');
    const gap = heading.left - nav.right;
    if (!nav.width || gap < 0 || gap > nav.width)
      issues.push(`menu to heading gap is ${Math.round(gap)}px`);
    const rightMargin = width - box('#page').right;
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
  return issues;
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
  for (const [view, ready] of [
    ['overview', '#universal-search .catalog-results .item-row'],
    ['skills', '#skill-content .markdown-body table'],
    ['connections', '[data-connection="layout"]'],
    ['projects', '#project-root'],
    ['tasks', '#workspace-live .resource-overview'],
    ['context', '#page select'],
    ['settings', '#connection-mode'],
    ['secrets', '.vault-view .vault-section'],
    ['catalog', '.catalog-settings-actions button'],
    ['compatibility', '#page table'],
  ]) {
    await page.locator(`#main-menu [data-view="${view}"]`).click();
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
    for (const width of [
      320, 390, 680, 681, 720, 721, 768, 1000, 1001, 1050, 1051, 1280, 1440, 1920, 2560, 3840,
    ]) {
      const height = width >= 1920 ? (width * 9) / 16 : 900;
      await page.setViewportSize({ width, height });
      const issues = await page.evaluate(measure);
      if (issues.length) failures.push(`${view} at ${width}px: ${issues.join(', ')}`);
    }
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
