'use strict';
/* global loadingId -- The surrounding workspace fixture controls polling. */

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');

const reports = JSON.parse(
  execFileSync(process.env.PYTHON || 'python3', ['-B', '-m', 'tests.fixtures.storage_reports'], {
    encoding: 'utf8',
  }),
);

// Only the fixture's ordinary state and settings reads pass through. All disk, job
// and cleanup requests are synthetic, including the apparent interrupted run.
module.exports = async function storage(page, layout, global) {
  const storage = page.locator('.storage-panel');
  const review = page.locator('.workspace-settings');
  const launch = page.locator('.workspace-launch');
  const field = (name) => page.getByLabel(name, { exact: true });
  const click = (name) => page.getByRole('button', { name, exact: true }).click();
  const mode = field('공간 확인 기준');
  const report = storage.locator('.storage-response');
  const now = Math.floor(Date.now() / 1000);
  const preset = {
    name: 'load-test',
    revision: reports.preset.estimate.revision,
    backend: 'compose',
    kind: 'job',
    seconds: 600,
    resources: { disk_mib: 24576, memory_mib: 512, cpu_millicores: 500 },
    credential_delivery: true,
    limits_supported: true,
    components: { app: { cpu_millicores: 500, memory_mib: 512 } },
  };
  const cache = reports.cleanup.cleanup;
  const writes = [];
  const measures = [];
  const submits = [];
  const accepted = [];
  let releaseSubmit;
  const heldSubmit = new Promise((resolve) => {
    releaseSubmit = resolve;
  });
  let releaseApproval;
  const heldApproval = new Promise((resolve) => {
    releaseApproval = resolve;
  });
  let diskReview;
  let proposalCount = 0;
  let automatic = false;
  let progress = false;
  let outcome;
  const handler = async (route) => {
    const request = route.request();
    const name = request.url().split('/').at(-1);
    if (request.method() === 'GET') {
      const response = await route.fetch();
      const json = await response.json();
      if (name === 'state') {
        if (!global) {
          json.workspace_runs.presets = [preset];
          if (accepted.length) {
            json.workspace_runs.jobs = accepted;
            json.workspace_runs.active_counts = { queued: accepted.length };
          }
        }
        json.workspace_runs.cache_in_progress = progress;
        json.workspace_runs.maintenance = outcome;
      } else {
        json.disk_review = diskReview;
        json.cache_auto = automatic;
        json.pending =
          diskReview?.status === 'pending'
            ? {
                id: diskReview.proposal_id,
                change: global ? { cleanup: cache } : { disk_once: diskReview.disk_once },
              }
            : null;
      }
      return route.fulfill({ response, json });
    }
    const body = request.postDataJSON();
    if (name === 'storage') {
      measures.push(body);
      const key = body.preset
        ? 'preset'
        : body.requested_mib
          ? 'direct'
          : body.cleanup
            ? 'cleanup'
            : body.scenario || 'current';
      const data = reports[key];
      return route.fulfill({
        json: body.cleanup ? { ...data, cleanup: { ...cache, auto_configured: automatic } } : data,
      });
    }
    if (name === 'submit') {
      if (diskReview.status !== 'accepted' || body.request_id !== diskReview.disk_once.request_id)
        return route.fulfill({
          status: 400,
          json: { error: '이 요청에 사용할 일회성 승인이 없습니다.' },
        });
      submits.push(body);
      diskReview.status = 'consumed';
      const job = {
        name: preset.name,
        kind: 'job',
        profile: 'web',
        backend: preset.backend,
        allocation: preset.resources,
        created: now + submits.length,
        finished: null,
        state: 'queued',
        id: String(submits.length).repeat(20),
      };
      accepted.unshift(job);
      diskReview.job_id = job.id;
      if (submits.length === 1) await heldSubmit;
      return route.fulfill({ json: job });
    }
    writes.push(body);
    switch (body.decision) {
      case 'propose_storage':
        diskReview = {
          proposal_id: 'p' + ++proposalCount,
          status: 'pending',
          expires: now + 300,
          origin: 'owner',
          ...(body.cleanup
            ? { cleanup: cache }
            : {
                disk_once: {
                  ...body.disk_once,
                  limit_mib: 20480,
                  disk_mib: 24576,
                  extra_mib: 4096,
                  seconds: 600,
                },
              }),
        };
        break;
      case 'accept':
        diskReview.status = 'accepted';
        await heldApproval;
        break;
      case 'reject':
        diskReview.status = 'rejected';
        break;
      case 'withdraw':
        diskReview.status = 'withdrawn';
        break;
      case 'enable_cleanup':
        automatic = true;
        break;
      case 'disable_cleanup':
        automatic = false;
        break;
      case 'apply_cleanup':
        outcome = {
          state: 'partial',
          checked_at: now,
          removed: 1,
          skipped: 1,
          removed_record_bytes: 1073741824,
          observed: [{ roles: ['hub'], free_change_mib: 128 }],
        };
        Object.assign(diskReview, { status: outcome.state, outcome });
        break;
      case 'recover_cleanup':
        progress = false;
        outcome = { state: 'interrupted', checked_at: now, removed: 0 };
        Object.assign(diskReview, { status: outcome.state, outcome });
        break;
    }
    return route.fulfill({
      json: { ...diskReview, auto_enabled: automatic, in_progress: progress },
    });
  };
  const match = /\/api\/v1\/(?:state|workspace\/(?:settings|storage|submit))$/;
  const poll = async () => {
    await page.evaluate(() => window.pollWorkspace());
    await page.waitForFunction(() => loadingId === null);
  };
  await page.evaluate(() => {
    window.manualPoll = true;
  });
  await page.waitForFunction(() => loadingId === null);
  await page.route(match, handler);
  try {
    await poll();
    if (!global) await click('실행 구성 다시 보기');
    assert.equal(measures.length, 0, 'Polling must not trigger a disk check');
    await storage.locator(':scope > summary').focus();
    await page.keyboard.press('Enter');
    await report.locator('h3').first().waitFor();
    assert.deepEqual(measures.at(-1), global ? {} : { preset: preset.name });
    if (global) {
      await report.getByText(/서버 등록 정보·태스크 DB/).waitFor();
      await mode.selectOption('cleanup');
      await click('공간 확인');
      await report.getByText(/개인 파일·DB/).waitFor();
      await report
        .getByText(/정리 제외 · 사용 중 2건 · 공유 1건.*정보 부족 1건.*참조 관계 있음 1건/)
        .waitFor();
      assert.deepEqual(measures.at(-1), { cleanup: true, goal_mib: 1024 });
      assert.equal(writes.length, 0);
      assert.match(await report.innerText(), /다음부터 묻지 않고 삭제합니다/);
      assert.match(await report.innerText(), /나중에 조건을 충족한 캐시도 포함/);
      assert(await report.getByRole('button', { name: '자동 정리 켜기' }).isDisabled());
      assert.doesNotMatch(await report.innerText(), /undefined|null|NaN/);
      await layout(page, 'storage-cleanup', report.locator('h3').first());
      await report.getByRole('checkbox').check();
      await click('자동 정리 켜기');
      await review.getByText(/자동 정리 승인 있음/).waitFor();
      assert.deepEqual(writes.at(-1), {
        decision: 'enable_cleanup',
        dedicated: true,
        revision: cache.revision,
        goal_mib: 1024,
      });
      await click('자동 정리 끄기');
      await review.getByText(/자동 정리 꺼짐/).waitFor();
      assert.deepEqual(writes.at(-1), { decision: 'disable_cleanup' });
      await click('공간 확인');
      await click('이번 정리 제안');
      await review.getByText(/빌드 캐시 정리 · 검토 대기/).waitFor();
      assert.deepEqual(writes.at(-1), {
        decision: 'propose_storage',
        cleanup: { revision: cache.revision, goal_mib: 1024 },
      });
      assert(await review.getByRole('button', { name: '승인하고 지금 삭제' }).isDisabled());
      await review.locator('.storage-consent input').check();
      await click('승인하고 지금 삭제');
      await review.getByText(/기록상 크기 1,024 MiB/).waitFor();
      assert.deepEqual(writes.at(-1), {
        decision: 'apply_cleanup',
        dedicated: true,
        id: 'p1',
      });
      assert.match(await review.innerText(), /여유 공간 변화 · Hub \+128 MiB/);
      progress = true;
      diskReview.status = 'executing';
      await poll();
      await page.locator('.storage-progress').waitFor();
      assert.match(await page.locator('.storage-progress').innerText(), /한도를 넘긴 요청은 거절/);
      await click('제안 상태 확인');
      await click('중단 여부 확인');
      await review.getByText(/전용 빌드 캐시 정리 · 중단됨/).waitFor();
      assert.deepEqual(writes.at(-1), { decision: 'recover_cleanup' });
      assert.equal(writes.filter((item) => item.decision === 'apply_cleanup').length, 1);
      await field('프로젝트별 한도 (MiB)').fill('4096');
      await field('디스크 쓰기 상한 검증 필수').check();
      const policy = JSON.parse(await field('설정 JSON').inputValue()).policy;
      assert.equal(policy.project_disk_mib, 4096);
      assert.equal(policy.require_disk_quota, true);
      assert.equal(writes.length, 5, 'Editing must not save changes');
      await review.getByText(/설정 저장을 누르면 모든 프로젝트/).waitFor();
      await review.getByText(/0 = 한도 끔.*기존 기록과 입력 파일은 보존/).waitFor();
      await layout(page, 'storage-policy', field('WSL 사용 한도 (MiB)'));
    } else {
      const text = await report.innerText();
      assert.doesNotMatch(text, /서버 등록 정보·태스크 DB|undefined|null|NaN/);
      assert.match(text, /Windows 호스트/);
      assert.match(text, /WSL 게스트/);
      assert.match(text, /VHDX 파일 길이 \/ 한도\s*미측정/);
      assert.match(text, /고정 한도 초과분\s*4,096 MiB/);
      assert.match(text, /현재 부족분\s*14,336 MiB/);
      assert.equal(await mode.locator('option[value=cleanup]').count(), 0);
      assert.match(text, /추가로 확보할 공간은 총 14 GiB입니다/);
      assert.match(text, /Windows 드라이브에 14,336 MiB를 더 확보/);
      assert.match(text, /4 GiB는 이번 작업에만 필요한 한도 증액분/);
      await layout(page, 'storage-wsl', report.locator('h3'));
      await click('이번 작업의 한도 예외 제안');
      await review.getByText(/일회성 디스크 예약 · 검토 대기/).waitFor();
      const grant = writes[0].disk_once;
      assert.equal(grant.revision, preset.revision);
      assert.match(grant.request_id, /^[0-9a-f-]{36}$/);
      assert(await review.getByRole('button', { name: '한 번만 승인' }).isDisabled());
      await review.locator('.storage-consent input').check();
      await click('한 번만 승인');
      try {
        assert(await launch.getByRole('button', { name: '실행 요청' }).isDisabled());
      } finally {
        releaseApproval();
      }
      const useGrant = launch.locator('.disk-grant input');
      await useGrant.waitFor();
      assert.equal(submits.length, 0, 'Approval must not submit');
      assert(!(await useGrant.isChecked()));
      diskReview.origin = 'mcp';
      await click('제안 상태 확인');
      await review.getByText(/제안한 세션에서만/).waitFor();
      assert(await useGrant.isHidden());
      diskReview.origin = 'owner';
      await click('제안 상태 확인');
      await useGrant.check();
      await click('실행 요청');
      await page.getByText('앱에 인증정보를 제공할지 확인하세요.', { exact: true }).waitFor();
      assert.equal(submits.length, 0);
      const sensitive = launch.getByLabel(/인증정보를 파일로/);
      await sensitive.check();
      const posted = page.waitForRequest('**/api/v1/workspace/submit');
      await click('실행 요청');
      await posted;
      try {
        // A state response with the accepted job arrives before the submit response.
        await poll();
        await launch.getByText(/실행 요청은 이미 접수됐습니다/).waitFor();
        assert(await page.getByRole('group', { name: '실행 현황', exact: true }).isVisible());
        assert(await launch.getByRole('button', { name: '실행 요청', exact: true }).isHidden());
      } finally {
        releaseSubmit();
      }
      await review.getByText(/일회성 디스크 예약 · 접수됨/).waitFor();
      assert.deepEqual(submits, [{ ...grant, reason: '' }]);
      await launch.locator('.job-additional > summary').click();
      assert(!(await sensitive.isChecked()));
      assert(!(await useGrant.isChecked()));
      assert(await useGrant.isHidden());
      await click('같은 검사 한 건 더 요청');
      assert.equal(submits.length, 1);
      await click('공간 확인');
      await click('이번 작업의 한도 예외 제안');
      await review.getByText(/일회성 디스크 예약 · 검토 대기/).waitFor();
      const secondGrant = writes.at(-1).disk_once;
      assert.notEqual(secondGrant.request_id, grant.request_id);
      await review.locator('.storage-consent input').check();
      await click('한 번만 승인');
      await useGrant.check();
      await sensitive.check();
      await click('같은 검사 한 건 더 요청');
      await launch.getByText(/총 2건/).waitFor();
      assert.equal(submits.length, 2);
      assert.equal(submits[1].additional_after, accepted[1].id);
      assert.equal(submits[1].request_id, secondGrant.request_id);
      await poll();
      assert(await launch.locator('.job-additional button.primary').isHidden());
      for (const job of accepted) {
        const card = page.locator('[data-job="' + job.id + '"]');
        await card
          .getByRole('button', { name: '작업 취소 · ' + preset.name + ' · ' + job.id })
          .waitFor();
        assert((await card.innerText()).includes(job.id));
      }
      const firstCancel = page.locator(
        '[data-job="' + accepted[1].id + '"] button[data-live-control]',
      );
      await firstCancel.focus();
      const extra = accepted.shift();
      await poll();
      assert.equal(await firstCancel.getAttribute('aria-label'), null);
      assert(await firstCancel.evaluate((node) => node === document.activeElement));
      accepted.unshift(extra);
      await poll();
      assert((await firstCancel.getAttribute('aria-label')).includes(accepted[1].id));
      for (const scenario of ['load', 'existing', 'requests']) {
        await mode.selectOption(scenario);
        await click('공간 확인');
        await report.getByText(/목표 10,000,000건/).waitFor();
        await report
          .getByText(/실행 구성과 예약량은 그대로입니다.*컨테이너별 디스크 예약/)
          .waitFor();
        assert.deepEqual(measures.at(-1), {
          scenario,
          count: 10000000,
          peak_extra_mib: 6144,
          safety_mib: 2048,
          ...(scenario === 'existing' ? {} : { sample_count: 100000, sample_mib: 160 }),
        });
        await report.getByText('추정 결과 · 실행 구성 미변경', { exact: true }).waitFor();
        if (scenario === 'load') {
          assert.match(await report.innerText(), /4,096 MiB/);
          assert.match(await report.innerText(), /고정 한도는 늘어나지 않습니다/);
          await layout(page, 'storage-load', report.locator('h3'));
        }
      }
      await mode.selectOption('load');
      const count = field('목표 건수');
      const sample = field('표본 건수');
      const numChecks = measures.length;
      await count.fill('123');
      await click('공간 확인');
      assert.equal(await sample.getAttribute('aria-invalid'), 'true');
      assert.equal(await sample.getAttribute('aria-describedby'), 'sample-count-error');
      await storage.getByText(/표본 100,000건이 목표 123건보다 많습니다/).waitFor();
      assert.equal(measures.length, numChecks);
      await mode.selectOption('requests');
      assert.equal(await count.inputValue(), '10000000');
      await mode.selectOption('load');
      assert.equal(await count.inputValue(), '123');
      await count.fill('10000000');
      assert.equal(await sample.getAttribute('aria-invalid'), 'false');
      const size = field('표본 크기 (MiB)');
      await sample.fill('123');
      await click('공간 확인');
      assert.equal(measures.length, numChecks);
      assert.equal(await size.getAttribute('aria-invalid'), 'true');
      assert.equal(await size.getAttribute('aria-describedby'), 'sample-size-error');
      await mode.selectOption('requests');
      assert.equal(await size.getAttribute('aria-invalid'), 'false');
      assert.equal(await sample.inputValue(), '100000');
      await mode.selectOption('load');
      assert.equal(await size.getAttribute('aria-invalid'), 'true');
      await sample.fill('100000');
      assert.equal(await size.getAttribute('aria-invalid'), 'false');
      await sample.fill('99');
      await size.fill('2');
      assert.equal(await size.getAttribute('aria-invalid'), 'false');
      await sample.fill('100');
      await click('새 표본도 2 MiB입니다');
      assert.equal(await size.getAttribute('aria-invalid'), 'false');
      await click('공간 확인');
      await report.getByText('추정 결과 · 실행 구성 미변경', { exact: true }).waitFor();
      assert.equal(measures.at(-1).sample_count, 100);
      assert.equal(measures.at(-1).sample_mib, 2);
      await mode.selectOption('direct');
      await click('공간 확인');
      await report.getByText(/예약 가능량 미확인/).waitFor();
      assert.deepEqual(measures.at(-1), { requested_mib: 1024 });
      assert.doesNotMatch(await report.innerText(), /undefined|null|NaN/);
      // Replacing a test with a service or vice versa must not offer a second submission.
      for (const kind of ['service', 'job']) {
        preset.kind = kind;
        accepted.splice(1);
        accepted[0].kind = kind === 'job' ? 'service' : 'job';
        await poll();
        await click('실행 구성 다시 보기');
        await launch.getByText(/같은 이름의 .*종료와 정리/).waitFor();
        assert(await launch.locator('.job-additional').isHidden());
        assert(await launch.locator('button.primary').isHidden());
      }
    }
  } finally {
    releaseSubmit();
    releaseApproval();
    for (const panel of [storage, review]) {
      if (await panel.evaluate((node) => node.open))
        await panel.locator(':scope > summary').click();
    }
    await page.unroute(match, handler);
    await poll();
    if (!global) await click('실행 구성 다시 보기');
    await page.evaluate(() => {
      window.manualPoll = false;
    });
  }
};
