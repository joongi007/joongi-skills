'use strict';

const assert = require('node:assert/strict');
const { writeFileSync } = require('node:fs');
const { join } = require('node:path');

async function capture(page, section, path) {
  await page.setViewportSize({ width: 1100, height: 900 });
  await section.evaluate((element) => {
    document.activeElement?.blur();
    const frame = document.createElement('div');
    frame.className = 'capture-frame';
    Object.assign(frame.style, {
      padding: '32px',
      background: '#f5f7fc',
      maxWidth: '860px',
      margin: 'auto',
    });
    element.before(frame);
    frame.append(element);
  });
  const frame = page.locator('.capture-frame');
  await frame.screenshot({ path, animations: 'disabled' });
  await frame.evaluate((node) => node.replaceWith(node.firstElementChild));
}

module.exports = async function delegation({ page, directory, mcp }) {
  page.setDefaultTimeout(8000);
  await page.setViewportSize({ width: 1336, height: 1050 });
  const press = (name) => page.getByRole('button', { name, exact: true }).click();
  const input = (name) => page.getByLabel(name, { exact: true });
  const text = (s) => page.getByText(s, { exact: true });
  const layout = async () => {
    for (const width of [320, 390, 800, 1360]) {
      await page.setViewportSize({ width, height: 950 });
      assert(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1),
        'width ' + width,
      );
    }
  };
  await input('작업 범위').selectOption('web');
  await press('실행 작업');
  const settings = text('설정과 제안');
  await settings.click();
  await input('구성 이름').fill('store');
  await input('실행 환경').selectOption('k3s');
  await input('공유 DB').selectOption('postgres17');
  await input('함께 쓸 프로젝트 ID (쉼표로 구분)').fill('api');
  await input('CPU 요청량 (m)').fill('120');
  await input('메모리 요청량 (MiB)').fill('128');
  await input('PVC 관리').selectOption('retain');
  await input('PVC 이름').fill('local-data');
  await input('미리 준비한 로컬 PV 이름').fill('web-db');
  await page.getByLabel('한 테이블을 공유하고 RLS로 분리').check();
  const database = JSON.parse(await input('설정 JSON').inputValue()).presets.store;
  assert.equal(database.backend, 'k3s');
  assert.equal(database.components.db.requests.cpu_millicores, 120);
  assert.equal(database.components.db.pv, 'web-db');
  assert.equal(database.components.db.pvc_policy, 'retain');
  assert.match(database.components.db.image, /@sha256:[0-9a-f]{64}$/);
  assert.equal(database.rls.tenant_column, 'tenant_id');
  assert.equal(database.network, undefined);
  assert.equal(database.components.db.host_port, 'auto');
  assert.equal(
    (await mcp('hub_workspace_status', {})).presets.some((p) => p.name === 'store'),
    false,
  );
  await layout();
  writeFileSync(
    join(directory, 'web', 'compose.yaml'),
    'services:\n  api:\n    image: example:test\n    cpus: "0.3"\n    environment:\n      TOKEN: fixture-do-not-forward\n    volumes: ["/tmp:/data"]\n',
  );
  await text('기존 YAML에서 설정 가져오기').click();
  await input('프로젝트 내 YAML 경로').fill('compose.yaml');
  await press('지원 설정 미리보기');
  const imported = page.locator('.import-preview');
  await imported.getByText('초안을 편집기에 넣기').waitFor();
  assert(!(await imported.innerText()).includes('fixture-do-not-forward'));
  assert((await imported.innerText()).includes('300'));
  await text('기존 YAML에서 설정 가져오기').click();
  await input('실행 환경').selectOption('compose');
  await input('공유 DB').selectOption('');
  await input('작업 종류').selectOption('script');
  await input('구성 이름').fill('quick');
  const quick = JSON.parse(await input('설정 JSON').inputValue()).presets.quick;
  assert.deepEqual([quick.kind, quick.network, quick.script_language], ['job', 'none', 'python']);
  assert.equal(quick.database, undefined);
  await press('설정 저장');
  await text('설정을 저장했습니다.').waitFor();
  await input('실행 구성').selectOption('quick');
  await input('격리 검사 스크립트').fill('assert 2 + 2 == 4');
  await text('이번 실행의 자원 상한 낮추기').click();
  await input('실행 CPU 상한 (m)').fill('250');
  await layout();
  if (process.env.JOONGI_CHECK_CAPTURE)
    await capture(page, page.locator('.workspace-launch'), process.env.JOONGI_CHECK_CAPTURE);
  await press('실행 요청');
  await text('실행 요청을 대기열에 넣었습니다.').waitFor();
  const state = await mcp('hub_workspace_status', {});
  assert(!JSON.stringify(state).includes('2 + 2'));
  assert.equal(state.jobs[0].allocation.cpu_millicores, 250);
  await page
    .locator('[data-job="' + state.jobs[0].id + '"]')
    .getByText('작업 취소')
    .click();
  const proposed = await mcp('hub_workspace_configure', {
    change: {
      presets: {
        verify: {
          backend: 'compose',
          kind: 'job',
          network: 'none',
          components: { check: { image: 'example:local@sha256:' + 'c'.repeat(64) } },
        },
      },
    },
  });
  assert.equal(proposed.status, 'pending');
  await settings.click();
  await page.getByLabel('변경 범위와 실행 권한을 확인했습니다.').check();
  await press('제안 승인 및 저장');
  await text('제안 승인 및 저장').waitFor({ state: 'hidden' });
  await press('비밀 관리');
  await input('실행 모드').selectOption('away');
  if (process.env.JOONGI_AWAY_CAPTURE)
    await capture(
      page,
      page.locator('.vault-section').filter({ hasText: '에이전트 실행' }),
      process.env.JOONGI_AWAY_CAPTURE,
    );
  await press('모드 적용');
  await page.getByText('비밀 관리에 반영했습니다.', { exact: true }).waitFor();
  assert.equal((await mcp('hub_workspace_configure', {})).automation, 'away');
  const review = await mcp('hub_environment', {
    action: 'prepare',
    preset: 'verify',
    bindings: { CHECK_KEY: 'input' },
  });
  assert.equal(review.status, 'pending');
  assert(!review.browser_opened);
  await press('환경 새로고침');
  const form = page.locator('.vault-editor').filter({ has: page.getByLabel('CHECK_KEY 값') });
  assert.equal(await form.getByLabel('전달 방식').inputValue(), 'compose');
  assert.equal(await form.getByLabel('ADDED', { exact: true }).inputValue(), 'skip');
  await form.getByLabel('CHECK_KEY 값').fill('fixture-only');
  await form.getByLabel('이 구성의 실행 허용 기간').selectOption('hour');
  await form.getByLabel('최대 실행 횟수').fill('3');
  await layout();
  await form.getByText('이 구성 승인', { exact: true }).click();
  await text('verify · 반복 허용')
    .waitFor()
    .catch(async (err) => {
      console.error(await page.locator('#notice').innerText());
      throw err;
    });
  const request = { action: 'status', preset: 'verify', request_id: review.request_id };
  assert.equal((await mcp('hub_environment', request)).remaining, 3);
  page.once('dialog', (d) => d.accept());
  await press('실행 허용 회수');
  await text('verify · 반복 허용').waitFor({ state: 'hidden' });
  assert.equal((await mcp('hub_environment', request)).status, 'unavailable');
  const handoff = await mcp('hub_secret', {
    action: 'handoff',
    alias: 'billing',
    kind: 'api_key',
    field: 'key',
    purpose: '임시 테스트 값 전달',
  });
  assert.equal(handoff.status, 'pending');
  await press('환경 새로고침');
  const card = page.locator('.vault-section').filter({ hasText: '에이전트가 원문을 요청했습니다' });
  await card.getByLabel('이번에 전달할 값').fill('temporary-fixture');
  await press('원문 한 번 전달');
  assert.equal(
    (await mcp('hub_secret', { action: 'status', request_id: handoff.request_id })).status,
    'pending',
  );
  await card.getByLabel('에이전트가 받은 값은 회수할 수 없음을 확인했습니다.').check();
  await layout();
  await press('원문 한 번 전달');
  await text('billing · 원문 수신 대기').waitFor();
  const take = { action: 'receive', request_id: handoff.request_id };
  assert.equal((await mcp('hub_secret', take)).value, 'temporary-fixture');
  assert.equal((await mcp('hub_secret', take)).status, 'unavailable');
  assert(!(await page.locator('body').innerText()).includes('temporary-fixture'));
};
