'use strict';
/* global loadingId -- Playwright evaluates polling checks in the Hub page. */

const assert = require('node:assert/strict');
const { join } = require('node:path');
const storage = require('./browser_storage.cjs');

async function layout(page, name, focus) {
  const initial = page.viewportSize();
  for (const width of [320, 390, 780, 1560]) {
    await page.setViewportSize({ width, height: width > 1000 ? 1120 : 844 });
    await page.evaluate(() => document.fonts.ready);
    assert(
      await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
      name + ' overflows at ' + width,
    );
    if (process.env.JOONGI_SCHEDULE_CAPTURE && width !== 320 && width !== 780) {
      await page.mouse.move(1, 1);
      await focus.evaluate(
        (node, block) => node.scrollIntoView({ block }),
        name.startsWith('storage-') && name !== 'storage-policy' ? 'start' : 'center',
      );
      await page.screenshot({
        path: join(process.env.JOONGI_SCHEDULE_CAPTURE, name + '-' + width + '.png'),
        animations: 'disabled',
      });
      if (name === 'queue' && width === 1560) {
        const box = await focus.evaluate((node) => {
          const { top, bottom, left, right } = node.parentElement.getBoundingClientRect();
          return {
            x: left - 24,
            y: top - 14,
            width: right - left + 48,
            height: bottom - top + 26,
          };
        });
        await page.screenshot({
          path: join(process.env.JOONGI_SCHEDULE_CAPTURE, 'queue-example.png'),
          animations: 'disabled',
          clip: box,
        });
      }
    }
  }
  await page.setViewportSize(initial);
}

async function queueView(page, job) {
  const row = page.locator('[data-job="' + job.id + '"]');
  const more = row.locator('.queue-info summary');
  const poll = async () => {
    await page.evaluate(() => window.pollWorkspace());
    await page.waitForFunction(() => loadingId === null);
  };
  await page.evaluate(() => {
    window.manualPoll = true;
  });
  await page.waitForFunction(() => loadingId === null);
  // Model steady historical observations without starting a worker or running a container.
  const available = {
    cpu_millicores: 1500,
    memory_mib: 1536,
    disk_mib: 4096,
    gpu_slots: 0,
  };
  let planned;
  const statistics = {
    count: 24,
    wait_seconds: { mean: 125, p50: 75, p95: 380, max: 490 },
    overtakes: 5,
    expired: 0,
    oom: 1,
    elapsed_seconds: 3680,
  };
  const forecast = {
    confidence: 'medium',
    earliest_seconds: 50,
    latest_seconds: 140,
    shadow_order: 'fair',
    shadow_next: true,
    shadow_wait_seconds: 95,
    estimated_seconds: 72,
    estimated_memory_mib: 2950,
  };
  let simulatedState = 'queued';
  const simulate = async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const runs = json.workspace_runs;
    Object.assign(runs.policy, {
      scheduling: 'protected',
      aging_seconds: 600,
      observability: true,
      shadow: true,
    });
    runs.capacity = { available };
    runs.queue_stats = {
      ...statistics,
      worker_cpu_ms: 116,
      groups: [
        { ...statistics, profile: 'web', level: 'full' },
        { ...statistics, profile: 'foreign-project', level: 'quick' },
      ],
    };
    runs.jobs = [
      {
        ...job,
        name: 'build',
        state: simulatedState,
        created: job.created - 695,
        kind: 'job',
        note: 'memory_mib_budget',
        level: 'full',
        retains_data: false,
        allocation: {
          cpu_millicores: 1000,
          memory_mib: 4096,
          disk_mib: 2048,
          gpu_slots: 0,
        },
        guidance: '계속 부족하면 실행 구성의 메모리 상한을 조정하세요.',
        schedule: {
          wait_seconds: 695,
          overtakes: 3,
          protected: true,
          protect_after_seconds: 600,
          available,
          adaptive_allocation: planned,
          next_check: '작업이 끝나거나 가용 자원이 갱신되면 확인합니다.',
          forecast,
          forecast_reason: '실행 이력이 부족합니다.',
        },
      },
      {
        id: 'running-check',
        profile: 'web',
        name: 'verify',
        kind: 'job',
        state: 'running',
        backend: 'compose',
        created: job.created - 120,
        started: job.created - 85,
        allocation: {
          cpu_millicores: 2500,
          memory_mib: 2048,
          disk_mib: 512,
          gpu_slots: 0,
        },
        usage: { cpu_millicores: 1750, memory_mib: 1120 },
      },
      {
        ...job,
        profile: 'foreign-project',
        id: 'foreign-job',
        name: 'do-not-display',
      },
    ];
    await route.fulfill({ response, json });
  };
  const state = '**/api/v1/state';
  await page.route(state, simulate);
  try {
    await poll();
    assert.match(await row.innerText(), /대기 11분 35초/);
    assert.match(await row.innerText(), /3회/);
    assert.match(await row.innerText(), /보호 중/);
    assert.match(await row.innerText(), /50초~2분 20초 후 · 신뢰도 보통/);
    assert.doesNotMatch(
      await page.locator('#workspace-live').textContent(),
      /foreign-|do-not-display/,
    );
    assert(!(await row.locator('.queue-info').evaluate((node) => node.open)));
    await more.focus();
    await page.keyboard.press('Enter');
    await row.getByText(/예상 대기 1분 35초 · 다음 실행 후보/).waitFor();
    const memory = row.getByRole('row', { name: /메모리/ }).getByRole('cell');
    assert.deepEqual(await memory.allTextContents(), ['4096 MiB', '1536 MiB']);
    assert.match(await row.innerText(), /최대 메모리 2950 MiB/);
    available.memory_mib = 2048;
    await poll();
    assert(await more.evaluate((node) => node === document.activeElement));
    assert.deepEqual(await memory.allTextContents(), ['4096 MiB', '2048 MiB']);
    const stats = page.locator('.queue-stats');
    await stats.locator('summary').click();
    assert.match(await stats.innerText(), /web \/ 전수 검사/);
    assert.match(await stats.innerText(), /P95 6분 20초/);
    assert.match(await stats.innerText(), /116 ms/);
    await layout(page, 'queue', row);
    planned = { ...available, memory_mib: 3072, disk_mib: 2048, cpu_millicores: 1000 };
    await poll();
    await row.getByRole('columnheader', { name: '배정 예정' }).waitFor();
    assert.deepEqual(await memory.allTextContents(), ['4096 MiB', '3072 MiB', '2048 MiB']);
    await layout(page, 'planned', row);
    planned = undefined;
    await page.setViewportSize({ width: 320, height: 844 });
    Object.assign(forecast, {
      confidence: 'high',
      earliest_seconds: 0,
      shadow_order: 'short',
    });
    await poll();
    assert.match(await row.innerText(), /지금부터 2분 20초 이내 · 신뢰도 높음/);
    assert.match(await row.innerText(), /짧은 작업부터/);
    const table = stats.getByRole('region');
    await table.focus();
    await table.evaluate((node) => {
      node.scrollLeft = 124;
    });
    forecast.confidence = 'low';
    await poll();
    assert(
      await table.evaluate((node) => node.scrollLeft === 124 && node === document.activeElement),
    );
    assert.doesNotMatch(await row.innerText(), /신뢰도|예상 시작|다음 실행 후보/);
    assert.match(await row.innerText(), /실행 이력이 부족합니다/);
    statistics.wait_seconds = null;
    await poll();
    assert.match(await stats.innerText(), /예약된 작업 없음/);
    assert.match(await stats.innerText(), /—/);

    // The same button label can have a different safety condition after a poll.
    const stop = row.getByRole('button', { name: '작업 취소' });
    const path = '**/api/v1/workspace/stop';
    const posts = [];
    let held;
    const trap = async (route) => {
      posts.push(route.request().postDataJSON());
      if (held) await held;
      await route.fulfill({ json: {} });
    };
    await page.route(path, trap);
    let release;
    try {
      await stop.focus();
      simulatedState = 'starting';
      await poll();
      assert(await row.evaluate((node) => node === document.activeElement));
      await stop.focus();
      simulatedState = 'queued';
      await poll();
      assert(await row.evaluate((node) => node === document.activeElement));
      held = new Promise((resolve) => {
        release = resolve;
      });
      const sent = page.waitForRequest(path);
      const returned = page.waitForResponse(path);
      await stop.click();
      await sent;
      simulatedState = 'starting';
      await poll();
      assert(await stop.isDisabled(), 'No duplicate submission when the job changes state');
      release();
      await returned;
      await row.locator('button[data-live-control^="stop:"]:enabled').waitFor();
      await page.waitForFunction(() => loadingId === null);
      assert.deepEqual(posts, [{ id: job.id, if_state: 'queued' }]);
    } finally {
      release?.();
      await page.unroute(path, trap);
    }
  } finally {
    await page.unroute(state, simulate);
    await page.setViewportSize({ width: 1336, height: 1000 });
    await poll();
    await page.evaluate(() => {
      window.manualPoll = false;
    });
  }
  // Cross-check the actual project-scoped MCP and UI on the same pending request.
  assert.equal(job.state, 'queued');
  assert(job.schedule.next_check);
  assert(!job.schedule.forecast);
  assert((await row.innerText()).includes(job.schedule.next_check));
  assert((await row.innerText()).includes(job.schedule.forecast_reason));
  assert.equal(await page.locator('.queue-stats').count(), 0);
  await storage(page, layout, false);
}

async function policyEditor(page, mcp) {
  const field = (name) => page.getByLabel(name, { exact: true });
  const settings = page.getByText('설정과 제안', { exact: true });
  const policy = async () => (await mcp('hub_workspace_status', {})).policy;
  const save = async () => {
    await page.getByRole('button', { name: '설정 저장', exact: true }).click();
    await field('대기 작업 실행 순서').waitFor({ state: 'detached' });
  };
  await settings.click();
  const before = await policy();
  assert.equal(before.auto_worker, false);
  const rejected = await mcp('hub_workspace_configure', {
    change: { policy: { scheduling: 'protected' } },
  });
  assert.equal(rejected.code, -32602, 'Project-scoped MCP cannot propose a global policy');
  const order = field('대기 작업 실행 순서');
  const threshold = field('보호 시작 기준 (초)');
  const compare = field('실행 순서 비교');
  assert.equal(await order.inputValue(), 'fair');
  assert(await threshold.isDisabled());
  await order.selectOption('protected');
  await threshold.fill('86401');
  await page.getByRole('button', { name: '설정 저장', exact: true }).click();
  assert(await threshold.evaluate((node) => !node.checkValidity()));
  await order.selectOption('fair');
  assert.equal(await threshold.inputValue(), '0');
  await order.selectOption('protected');
  await threshold.fill('90');
  await field('자원 압박 시 새 실행 보류').check();
  await compare.check();
  await field('자원 실측').uncheck();
  assert(await compare.isDisabled());
  assert(!(await compare.isChecked()));
  await field('자원 실측').check();
  await compare.check();
  await layout(page, 'policy', field('자원 압박 시 새 실행 보류'));
  assert.deepEqual(await policy(), before, 'Editing a policy must not submit it');
  await save();
  const changed = await policy();
  assert.deepEqual(changed, {
    ...before,
    scheduling: 'protected',
    aging_seconds: 90,
    pressure_guard: true,
    shadow: true,
  });
  const { id } = await mcp('hub_workspace_submit', { preset: 'inspect' });
  const status = () => mcp('hub_workspace_status', { id });
  const pending = await status();
  assert.equal(pending.state, 'queued');
  assert.equal(pending.schedule.protect_after_seconds, 90);
  assert(!pending.schedule.forecast);
  await page.evaluate(() => window.pollWorkspace());
  const row = page.locator('[data-job="' + id + '"]');
  await row.getByText('보호 전 · 기준 1분 30초', { exact: true }).waitFor();
  assert((await row.innerText()).includes(pending.schedule.forecast_reason));
  await row.locator('.queue-info summary').click();
  assert.match(await row.innerText(), /미확인/);
  await layout(page, 'observed', row);
  await settings.click();
  await page.getByRole('button', { name: '대기 정책 기본값 복원' }).click();
  assert.equal(await order.inputValue(), 'fair');
  assert.equal(await threshold.inputValue(), '0');
  assert(await field('자원 실측').isChecked());
  assert.deepEqual(await policy(), changed, 'Reset needs the same explicit save as selection');
  await save();
  assert.deepEqual(await policy(), before);
  const restored = await status();
  assert.equal(restored.state, 'queued');
  assert.equal(restored.schedule.protect_after_seconds, 0);
  assert((await row.innerText()).includes(restored.schedule.forecast_reason));
  assert(await row.locator('.queue-info[open]').isVisible());
  await row.getByRole('button', { name: '작업 취소' }).click();
  await row.getByText('취소됨', { exact: true }).waitFor();
  const cancelled = await status();
  assert.equal(cancelled.state, 'cancelled');
  assert.equal(cancelled.timeline.reserved, undefined);
  assert.equal((await mcp('hub_workspace_status', {})).queue_stats.wait_seconds, null);
  await page
    .locator('.queue-stats')
    .getByText(/예약된 작업 없음/)
    .waitFor();
  await row.getByText('실행 기록', { exact: true }).click();
  const timeline = row.getByLabel('대기 및 실행 이력');
  await timeline.getByText(/요청 종료/).waitFor();
  assert.match(await row.innerText(), /요청 CPU/);
  assert.match(await timeline.innerText(), /요청 접수/);
  assert.doesNotMatch(await timeline.innerText(), /예약 확정|자원 반환/);
  await layout(page, 'history', timeline);
  await row.getByText('실행 기록', { exact: true }).click();
  await storage(page, layout, true);
}

module.exports = { queueView, policyEditor };
