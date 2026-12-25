'use strict';

window.createProjectViews = ({
  el,
  badge,
  button,
  api,
  run,
  load,
  showNotice,
  title,
  replacePage,
  getProfile,
  getProjects,
}) => {
  const jobResources = (resources = {}) =>
    [
      resources.cpu_millicores == null ? null : `CPU ${resources.cpu_millicores}m`,
      resources.memory_mib == null ? null : `메모리 ${resources.memory_mib} MiB`,
      resources.disk_mib == null ? null : `디스크 ${resources.disk_mib} MiB`,
      resources.gpu_slots ? `GPU ${resources.gpu_slots}슬롯` : null,
    ]
      .filter(Boolean)
      .map((part) => part.replaceAll(' ', '\u00a0'))
      .join(' · ');

  function workspaceLive(work) {
    const scope = getProfile();
    if (!work?.policy) return [];
    const statuses = {
      queued: '대기 중',
      starting: '준비 중',
      running: '실행 중',
      cleaning: '정리 중',
      stopped: '중지됨',
      succeeded: '완료',
      failed: '실패',
      cancelled: '취소됨',
    };
    const reasons = {
      module_disabled: '필요한 모듈이 꺼져 있습니다.',
      lease_released: '마지막 세션 또는 공유 서비스 사용이 끝났습니다.',
      awaiting_worker: '작업 관리자가 아직 접수하지 않았습니다.',
      paused_by_owner: '사용자가 새 작업 실행을 일시 중지했습니다.',
      windows_capacity_unknown: 'Windows 드라이브 또는 호스트 상태를 확인할 수 없습니다.',
      concurrency_limit: '동시 실행 한도에 도달했습니다.',
      host_port_in_use:
        '고정 포트가 이미 사용 중입니다. 포트를 비우거나 자동 배정으로 바꾼 뒤 다시 실행하세요.',
      host_port_reserved: '다른 Hub 작업이 같은 로컬 포트를 사용 중입니다.',
      cpu_millicores_budget: 'CPU 여유를 기다리고 있습니다.',
      memory_mib_budget: '메모리 여유를 기다리고 있습니다.',
      disk_mib_budget: '디스크 여유를 기다리고 있습니다.',
      project_disk_budget: '프로젝트 볼륨을 저장할 디스크가 부족합니다.',
      project_disk_unknown: '프로젝트 드라이브의 여유 공간을 확인할 수 없습니다.',
      gpu_budget: 'GPU가 사용 중이거나 GPU 한도에 도달했습니다.',
      gpu_capacity_unknown: 'GPU 상태를 확인할 수 없습니다.',
      capacity_unknown: '현재 자원 여유를 확인할 수 없습니다.',
      worker_sample_stale: '작업 관리자가 새 자원 측정값을 기다리고 있습니다.',
      queue_expired: '대기 한도를 넘어 요청을 종료했습니다.',
      registration_changed: '대기 중 프로젝트나 실행 구성이 변경됐습니다.',
      launch_failed: '실행에 실패했습니다. 로컬 런타임과 이미지를 확인하세요.',
      kubeconfig_changed:
        '전용 kubeconfig가 변경됐습니다. 원래 클러스터와 파일을 확인해야 작업을 정리할 수 있습니다.',
      credentials_changed: '연결한 키가 변경되었거나 사용 권한이 회수되어 중지합니다.',
      cleanup_retry: '정리하지 못한 리소스가 있어 다시 확인합니다.',
      runtime_unavailable: '실행 환경의 상태를 확인할 수 없습니다.',
      lease_expired_or_runtime_missing: '보관 기한이 끝났거나 실행 환경이 사라졌습니다.',
    };
    const available = work.capacity?.available;
    const active = work.jobs.filter((job) => job.finished == null);
    const summary = el(
      'div',
      { class: 'resource-overview', 'aria-label': '실행 현황' },
      ...[
        ['실행 중', active.filter((j) => j.state === 'running').length],
        ['시작·대기', active.filter((j) => ['starting', 'queued'].includes(j.state)).length],
        ['서비스 주소', active.reduce((n, j) => n + (j.endpoints?.length || 0), 0)],
        ['세션 자동 회수', work.policy.agent_sessions ? '켜짐' : '꺼짐'],
      ].map(([label, value]) => el('div', {}, el('small', {}, label), el('strong', {}, value))),
    );
    const rows = work.jobs.map((job) => {
      const details = el(
        'details',
        { class: 'task-details workspace-run-details' },
        el('summary', {}, '실행 기록'),
      );
      details.addEventListener('toggle', () => {
        if (!details.open || details.querySelector('pre')) return;
        run(async () => {
          const result = await api(`/api/v1/workspace?id=${encodeURIComponent(job.id)}`);
          details.append(el('pre', {}, result.log || '저장된 로그가 없습니다.'));
        });
      });
      details.dataset.liveControl = 'record:' + job.id;
      const stoppable = ['queued', 'starting', 'running'].includes(job.state);
      const stop = button(
        job.kind === 'service' && job.state !== 'queued' ? '환경 중지' : '작업 취소',
        () =>
          run(async () => {
            await api('/api/v1/workspace/stop', {
              method: 'POST',
              body: JSON.stringify({ id: job.id }),
            });
            stop.blur();
            await load({ quiet: true });
          }, stop),
        'small',
      );
      stop.dataset.liveControl = 'stop:' + job.id;
      return el(
        'section',
        { class: 'connection', 'data-job': job.id },
        el(
          'div',
          { class: 'connection-head' },
          el('h3', {}, `${job.profile} / ${job.name}`),
          badge(statuses[job.state] || job.state),
        ),
        el('small', {}, `${job.backend} · ${jobResources(job.allocation)}`),
        reasons[job.note] ? el('p', {}, reasons[job.note]) : null,
        job.keep_running
          ? badge('상시 실행')
          : job.session_count
            ? badge('세션 ' + job.session_count + '개')
            : null,
        (job.endpoints || []).map((endpoint) =>
          el(
            'div',
            { class: 'workspace-endpoint' },
            el('code', {}, endpoint),
            button(
              '주소 복사',
              () =>
                run(async () => {
                  await navigator.clipboard.writeText(endpoint);
                  showNotice('서비스 주소를 복사했습니다.');
                }),
              'small',
            ),
          ),
        ),
        stoppable ? stop : details,
      );
    });
    const pause = button(
      work.policy.pause_new ? '새 작업 받기' : '새 작업 일시 중지',
      () =>
        run(async () => {
          const result = await api('/api/v1/workspace/pause', {
            method: 'POST',
            body: JSON.stringify({ paused: !work.policy.pause_new }),
          });
          showNotice(
            result.paused
              ? '새 작업이 대기합니다. 기존 작업은 계속 실행됩니다.'
              : '새 작업을 받습니다.',
          );
          pause.blur();
          await load({ quiet: true });
        }, pause),
      'small',
    );
    pause.dataset.liveControl = work.policy.pause_new ? 'resume' : 'pause';
    return [
      summary,
      el(
        'div',
        { class: 'connection-head' },
        available
          ? el('p', {}, `남은 공용 예산 · ${jobResources(available)}`)
          : el(
              'p',
              {},
              reasons[work.capacity?.error] ||
                '작업 관리자가 자원 여유를 아직 확인하지 않았습니다.',
            ),
        scope === 'global' && work.enabled ? pause : null,
      ),
      work.policy.pause_new ? el('p', {}, '새 작업 일시 중지 중') : null,
      work.maintenance?.state === 'completed'
        ? el('p', {}, `최근 정리에서 이미지 ${work.maintenance.removed_images}개를 제거했습니다.`)
        : null,
      active.length
        ? el('div', {}, rows.slice(0, active.length))
        : el('p', {}, '실행 중인 작업이 없습니다.'),
      rows.length > active.length
        ? el(
            'div',
            { class: 'workspace-history' },
            el('h3', {}, '종료한 작업 ' + (rows.length - active.length) + '개'),
            rows.slice(active.length),
          )
        : null,
    ].filter(Boolean);
  }

  function refreshWorkspaceLive(live, work) {
    const next = live.cloneNode(false);
    next.append(...workspaceLive(work));
    if (live.isEqualNode(next)) return;
    const focused = document.activeElement;
    // Keep log contents and in-flight controls only for the same job and action.
    const controls = new Map(
      [...next.querySelectorAll('[data-live-control]')].map((node) => [
        node.dataset.liveControl,
        node,
      ]),
    );
    for (const old of live.querySelectorAll('[data-live-control]')) {
      const fresh = controls.get(old.dataset.liveControl);
      if (!fresh || !(old.open || old.disabled || old.contains(focused))) continue;
      if (old.tagName === 'BUTTON' && old.textContent !== fresh.textContent) {
        if (!old.disabled) continue;
        old.textContent = fresh.textContent;
      }
      fresh.replaceWith(old);
    }
    live.replaceChildren(...next.children);
    if (live.contains(focused) && focused !== document.activeElement)
      focused.focus({ preventScroll: true });
  }

  function monitorPanel() {
    const scope = getProfile();
    const body = el('div', { class: 'workspace-editor' });
    const panel = el(
      'details',
      { class: 'task-details' },
      el('summary', {}, '실측 통계와 공용 서비스'),
      body,
    );
    const endpoint = '/api/v1/workspace/monitor';
    const flags = {
      insufficient_samples: '측정값 부족',
      failed_run: '실패 이력 있음',
      cpu_throttled: 'CPU 제한 발생',
      memory_pressure: '메모리 여유 부족',
      memory_growth: '메모리 최저치가 계속 증가함',
    };
    const names = {
      memory_mib: '메모리 (MiB)',
      cpu_millicores: 'CPU (m)',
      read_kib_s: '읽기 (KiB/s)',
      write_kib_s: '쓰기 (KiB/s)',
      throttled_periods: 'CPU 제한 횟수',
    };
    let generation = 0;
    async function refresh() {
      const id = ++generation;
      const data = await api(endpoint);
      if (id !== generation || scope !== getProfile() || !panel.open) return;
      body.replaceChildren(
        button('통계 새로고침', () => run(refresh), 'small'),
        el(
          'p',
          { class: 'hint' },
          data.modules.observability?.enabled
            ? '현재 Hub 프로세스와 실행 중인 Compose 작업을 측정합니다. JVM 힙과 컨테이너 전체 메모리는 다릅니다.'
            : '공용 범위의 설정과 제안에서 자원 실측을 켜면 CPU와 메모리 사용량을 확인할 수 있습니다.',
        ),
      );
      const growthNote = (growth) =>
        el(
          'p',
          { class: 'hint' },
          '20분간 5분 단위 최저치가 ' +
            growth.floor_mib.join(' → ') +
            ' MiB로 올랐습니다. 누수로 단정하기 전에 부하와 캐시 변화를 확인하세요.',
        );
      if (data.hub_memory) {
        body.append(
          el('strong', {}, '현재 Hub 프로세스 · RSS ' + data.hub_memory.rss_mib + ' MiB'),
        );
        if (data.hub_memory.growth) body.append(growthNote(data.hub_memory.growth));
      }
      const moduleNames = {
        observability: '자원 실측',
        routing: '자동 포트',
        infrastructure: '공용 인프라',
      };
      const modules = el('div', { class: 'module-summary' });
      body.append(modules);
      for (const [name, info] of Object.entries(data.modules)) {
        modules.append(
          el(
            'details',
            {},
            el('summary', {}, moduleNames[name] + ' · ' + (info.enabled ? '켜짐' : '꺼짐')),
            el('p', {}, info.impact),
          ),
        );
      }
      for (const service of data.services) {
        const lease = async (action) => {
          if (scope !== getProfile()) return;
          await api('/api/v1/workspace/lease', {
            method: 'POST',
            body: JSON.stringify({ service: service.service, revision: service.revision, action }),
          });
          await refresh();
        };
        body.append(
          el(
            'section',
            { class: 'connection' },
            el('h3', {}, service.service + ' · ' + service.state),
            service.other_sessions
              ? el('p', {}, '다른 세션에서 사용 중입니다. 각 세션이 사용 권한을 따로 관리합니다.')
              : null,
            (service.endpoints || []).map((value) => el('code', {}, value)),
            service.expires
              ? el('p', {}, '사용 기한 ' + new Date(service.expires * 1000).toLocaleString())
              : null,
            button(
              service.expires ? '사용 연장' : '최대 30분 사용',
              () => run(() => lease('acquire')),
              'small',
            ),
            service.expires
              ? button('사용 종료', () => run(() => lease('release')), 'small')
              : null,
          ),
        );
      }
      const sampled = data.insights.filter((item) => item.samples);
      if (data.insights.length && !sampled.length)
        body.append(
          el(
            'p',
            {},
            '측정값이 없습니다. 작업 관리자와 Compose 서비스를 실행한 뒤 통계를 새로고침하세요.',
          ),
        );
      for (const item of sampled) {
        const card = el(
          'section',
          { class: 'connection' },
          el('h3', {}, item.profile + ' / ' + item.preset + ' · ' + item.samples + '회 측정'),
          el('p', {}, '설정 상한 · ' + jobResources(item.limits)),
          item.last_sample
            ? el('small', {}, '최근 측정 ' + new Date(item.last_sample * 1000).toLocaleString())
            : null,
        );
        if (item.growth) card.append(growthNote(item.growth));
        for (const [key, stats] of Object.entries(item.stats)) {
          card.append(
            el(
              'div',
              { class: 'workspace-stat' },
              el('strong', {}, names[key] || key),
              item.limits[key]
                ? el('meter', {
                    min: 0,
                    max: item.limits[key],
                    value: stats.p95,
                    'aria-label': names[key] + ' P95',
                  })
                : null,
              el(
                'span',
                {},
                '최소 ' +
                  stats.min +
                  ' · 평균 ' +
                  stats.mean +
                  ' · P50 ' +
                  stats.p50 +
                  ' · P95 ' +
                  stats.p95 +
                  ' · 최대 ' +
                  stats.max,
              ),
            ),
          );
        }
        card.append(
          el(
            'p',
            {},
            item.recommended
              ? '다음 실행 권장량 · ' + jobResources(item.recommended)
              : '추천 보류 · ' + item.flags.map((f) => flags[f] || f).join(', '),
          ),
        );
        body.append(card);
      }
    }
    panel.addEventListener('toggle', () => {
      if (panel.open) run(refresh);
      else {
        generation++;
        body.replaceChildren();
      }
    });
    return panel;
  }

  function settingsPanel() {
    const scope = getProfile();
    const global = scope === 'global';
    const body = el('div', { class: 'workspace-editor' });
    const panel = el('details', { class: 'task-details' }, el('summary', {}, '설정과 제안'), body);
    const endpoint = '/api/v1/workspace/settings';
    let loadedRevision;
    let dirty = false;
    body.addEventListener('input', (event) => {
      if (!event.target.closest('.workspace-review')) dirty = true;
    });
    const pretty = (value) => JSON.stringify(value, null, 2);
    let generation = 0;
    async function read() {
      const id = ++generation;
      const { revision, current, pending } = await api(endpoint);
      if (id !== generation || scope !== getProfile()) return;
      const apply = async (decision, change) => {
        if (scope !== getProfile() || body.hasAttribute('aria-busy')) return;
        const controls = body.querySelectorAll(':enabled:is(input, select, textarea, button)');
        for (const control of controls) control.disabled = true;
        body.setAttribute('aria-busy', 'true');
        try {
          await api(endpoint, {
            method: 'POST',
            body: JSON.stringify({
              revision,
              decision,
              ...(decision === 'save' ? { change } : { id: pending.id }),
            }),
          });
          if (scope !== getProfile()) return;
          await load();
          panel.open = false;
          body.replaceChildren();
          showNotice(decision === 'reject' ? '제안을 거절했습니다.' : '설정을 저장했습니다.');
        } finally {
          for (const control of controls) control.disabled = false;
          body.removeAttribute('aria-busy');
        }
      };
      body.querySelector('.workspace-review')?.remove();
      if (pending) {
        const reviewPanel = proposal(pending, current, apply);
        body.prepend(reviewPanel);
      }
      if (loadedRevision === revision && body.querySelector('textarea')) return;
      const draft = dirty ? body.querySelector('textarea')?.value : null;
      dirty = false;
      loadedRevision = revision;
      const reviewPanel = body.querySelector('.workspace-review');
      body.replaceChildren(
        el(
          'p',
          {},
          global
            ? '공용 정책은 모든 프로젝트에 적용됩니다. 자동 실행을 켜면 접수한 작업을 처리할 수 있습니다.'
            : '이 프로젝트에서 사용할 실행 구성을 등록합니다. 같은 이름을 저장하면 해당 구성만 교체됩니다.',
        ),
      );
      if (reviewPanel) body.prepend(reviewPanel);
      if (draft)
        body.append(
          el(
            'details',
            {},
            el('summary', {}, '설정이 바뀌었습니다. 이전 입력 내용 보기'),
            el('pre', {}, draft),
          ),
        );
      function proposal(pending, current, apply) {
        const accept = button(
          '제안 승인 및 저장',
          () => run(() => apply('accept'), accept),
          'primary',
        );
        const review = el('input', { type: 'checkbox' });
        review.addEventListener('change', () => {
          accept.disabled = !review.checked;
        });
        accept.disabled = true;
        const changed = global ? pending.change.policy : pending.change.presets;
        const original = global ? current.policy : current.presets;
        const before = Object.fromEntries(
          Object.keys(changed).map((k) => [k, Object.hasOwn(original, k) ? original[k] : null]),
        );
        return el(
          'section',
          { class: 'workspace-review' },
          el('h3', {}, 'MCP 설정 제안 · ' + scope),
          el(
            'p',
            {},
            '승인 후에는 에이전트가 등록된 구성을 실행할 수 있습니다. 이미지, 명령, 네트워크, 파일 접근과 공용 정책을 확인하세요.',
          ),
          el('strong', {}, '변경 전'),
          el('pre', {}, pretty(before)),
          el('strong', {}, '제안 내용'),
          el(
            'pre',
            {},
            pretty(changed).replace(
              /[\u202a-\u202e\u2066-\u2069]/gu,
              (c) => '\\u' + c.charCodeAt(0).toString(16),
            ),
          ),
          el('label', {}, review, ' 변경 범위와 실행 권한을 확인했습니다.'),
          el(
            'div',
            { class: 'form-actions' },
            accept,
            button('제안 거절', () => run(() => apply('reject'))),
          ),
        );
      }
      const field = (label, value, type = 'text') => {
        const input = el('input', {
          type,
          'aria-label': label,
          value: String(value),
        });
        grid.append(el('label', {}, label, input));
        return input;
      };
      const grid = el('div', { class: 'workspace-fields' });
      const json = el('textarea', {
        'aria-label': '설정 JSON',
        rows: 12,
        spellcheck: 'false',
      });
      const advanced = el('details', {}, el('summary', {}, '설정 JSON 직접 편집'), json);
      const save = button(
        '설정 저장',
        () =>
          run(async () => {
            const change = JSON.parse(json.value);
            await apply('save', change);
          }, save),
        'primary',
      );
      if (global) {
        const policy = current.policy;
        const fields = [
          ['cpu_millicores', 'CPU (1000m = 1 CPU)'],
          ['memory_mib', '메모리 (MiB)'],
          ['disk_mib', '디스크 (MiB)'],
          ['parallel', '전체 동시 작업'],
          ['per_project', '프로젝트별 동시 작업'],
          ['gpu_slots', 'GPU 슬롯 (0 또는 1)'],
        ];
        const inputs = fields.map(([key, label]) => [key, field(label, policy[key], 'number')]);
        const drives = field(
          'WSL에서 확인할 Windows 드라이브',
          (policy.windows_drives || []).join(', '),
        );
        drives.placeholder = '예: C:, D:';
        const auto = el('input', { type: 'checkbox' });
        auto.checked = policy.auto_worker;
        grid.append(el('label', {}, auto, ' 작업 접수 시 관리자 자동 시작'));
        const modules = [
          [
            'agent_sessions',
            '세션 자동 회수',
            '작업 관리자를 자동 시작하고 마지막 로컬 stdio 세션이 끝나면 임시 작업을 정리합니다.',
          ],
          [
            'auto_modules',
            '기능 자동 활성화',
            '등록된 프로젝트의 로컬 stdio 에이전트가 필요할 때 공용 포트 배정과 자원 실측을 켤 수 있습니다. 직접 끌 때까지 유지됩니다.',
          ],
          ['observability', '자원 실측', 'Compose 작업의 CPU·메모리·디스크 I/O를 측정합니다.'],
          [
            'routing',
            '자동 포트와 로컬 도메인',
            '같은 컴퓨터의 다른 프로세스도 접속할 수 있습니다.',
          ],
          [
            'infrastructure',
            '공용 인프라',
            '허용한 프로젝트가 서비스를 함께 실행합니다. 끄면 임대 작업을 정리합니다.',
          ],
        ].map(([key, label, hint]) => {
          const check = el('input', { type: 'checkbox', 'aria-label': label });
          check.checked = !!policy[key];
          grid.append(el('label', {}, check, ' ' + label, el('small', {}, hint)));
          return [key, check];
        });
        const update = () => {
          for (const [key, check] of modules) policy[key] = check.checked;
          for (const [key, input] of inputs) policy[key] = Number(input.value);
          auto.disabled = policy.agent_sessions;
          if (policy.agent_sessions) auto.checked = true;
          policy.windows_drives = drives.value
            .toUpperCase()
            .split(/[,\s]+/)
            .filter(Boolean);
          policy.auto_worker = auto.checked;
          json.value = pretty({ policy });
        };
        grid.addEventListener('input', update);
        update();
      } else {
        const presets = current.presets;
        const choose = el(
          'select',
          { 'aria-label': '편집할 구성' },
          el('option', { value: '' }, '새 구성'),
          Object.keys(presets).map((name) => el('option', { value: name }, name)),
        );
        body.append(choose);
        const name = field('구성 이름', Object.keys(presets).length ? '' : 'dev');
        const image = field('로컬 이미지', '');
        image.placeholder = 'my-app:dev';
        const kind = el(
          'select',
          { 'aria-label': '실행 유형' },
          el('option', { value: 'service' }, '개발 서비스'),
          el('option', { value: 'job' }, '일회성 테스트'),
        );
        grid.append(el('label', {}, '실행 유형', kind));
        const cpu = field('CPU (1000m = 1 CPU)', 500, 'number');
        const memory = field('메모리 (MiB)', 512, 'number');
        const command = field('명령 배열 (비우면 이미지 기본 명령)', '');
        command.placeholder = '["/app/server"]';
        const port = field('컨테이너 포트 (선택)', '', 'number');
        const hostname = field('로컬 도메인 (선택)', '');
        hostname.placeholder = 'app.localhost';
        const engine = el(
          'select',
          { 'aria-label': '공유 DB' },
          el('option', { value: '' }, '일반 구성'),
          el('option', { value: 'postgres17' }, 'PostgreSQL 17'),
          el('option', { value: 'valkey8' }, 'Valkey 8'),
        );
        grid.append(el('label', {}, '공유 DB', engine));
        const peers = field('함께 쓸 프로젝트 ID (쉼표로 구분)', '');
        const keep = el('input', { type: 'checkbox' });
        grid.append(
          el(
            'label',
            {},
            keep,
            ' 상시 실행',
            el(
              'small',
              {},
              '공유하지 않는 개발 서비스만 지원합니다. 직접 중지할 때까지 사용 시간 제한을 적용하지 않습니다.',
            ),
          ),
        );
        const adaptive = el('input', { type: 'checkbox' });
        grid.append(el('label', {}, adaptive, ' 실측 권장량으로 실행'));
        engine.addEventListener('change', () => {
          if (engine.value) {
            kind.value = 'service';
            image.value =
              engine.value === 'postgres17' ? 'postgres:17-alpine' : 'valkey/valkey:8-alpine';
            port.value = engine.value === 'postgres17' ? '5432' : '6379';
            hostname.value = '';
            command.value = '';
          }
          update();
        });
        function update() {
          const unit = {
            image: image.value.trim(),
            cpu_millicores: Number(cpu.value),
            memory_mib: Number(memory.value),
          };
          if (port.value) {
            unit.port = Number(port.value);
            unit.host_port = 'auto';
          }
          if (hostname.value.trim()) unit.hostname = hostname.value.trim();
          if (engine.value)
            unit.data = engine.value === 'postgres17' ? '/var/lib/postgresql/data' : '/data';
          if (command.value.trim()) {
            try {
              unit.command = JSON.parse(command.value);
            } catch {
              json.value = '';
              return;
            }
          }
          json.value = pretty({
            presets: {
              [name.value.trim()]: {
                backend: 'compose',
                kind: kind.value,
                components: engine.value ? { db: unit } : { app: unit },
                ...(engine.value ? { database: engine.value } : {}),
                ...(peers.value.trim()
                  ? { share_with: peers.value.split(',').map((v) => v.trim()) }
                  : {}),
                ...(keep.checked ? { keep_running: true } : {}),
                ...(adaptive.checked ? { adaptive: true } : {}),
              },
            },
          });
        }
        grid.addEventListener('input', update);
        choose.addEventListener('change', () => {
          grid.hidden = !!choose.value;
          advanced.open = !!choose.value;
          if (choose.value)
            json.value = pretty({
              presets: { [choose.value]: presets[choose.value] },
            });
          else update();
        });
        update();
      }
      json.addEventListener('input', () => {
        grid.hidden = true;
      });
      body.append(
        grid,
        el(
          'p',
          { class: 'hint' },
          global
            ? 'WSL에서는 가상 디스크와 프로젝트가 있는 Windows 드라이브를 입력하세요. 예: C:, D:'
            : '포트를 입력하면 자동으로 배정합니다. 공유 DB는 공용 인프라와 자동 포트를 켜고 로컬 이미지 태그를 확인하세요. 비밀번호와 토큰은 입력하지 마세요.',
        ),
        advanced,
        save,
      );
    }
    panel.addEventListener('toggle', () => {
      if (panel.open && !body.hasAttribute('aria-busy')) run(read);
    });
    return panel;
  }

  function workspaceLaunch(work = {}) {
    const names = work.presets || [];
    const props = { class: 'workspace-launch', 'data-presets': JSON.stringify(names) };
    if (!names.length)
      return el(
        'div',
        props,
        el('p', {}, '등록한 실행 구성이 없습니다. 아래 설정과 제안에서 추가하세요.'),
      );
    const preset = el(
      'select',
      { 'aria-label': '실행 구성' },
      names.map((item) => el('option', { value: item.name }, item.name)),
    );
    const reason = el('input', {
      'aria-label': '전수 검사 사유',
      maxlength: 240,
      placeholder: '전수 검사 사유',
    });
    const allocation = el('p', { class: 'hint' });
    const setReasonVisibility = () => {
      const selected = names.find((item) => item.name === preset.value);
      reason.hidden = selected?.level !== 'full';
      allocation.textContent = selected
        ? `${selected.backend} · ${jobResources(selected.resources)}${selected.keep_running ? ' · 상시 실행' : ''}${Object.values(selected.ports || {}).includes('auto') ? ' · 포트 자동 배정' : ''}`
        : '';
    };
    preset.addEventListener('change', setReasonVisibility);
    setReasonVisibility();
    const submit = button(
      '실행 요청',
      () =>
        run(async () => {
          const job = await api('/api/v1/workspace/submit', {
            method: 'POST',
            body: JSON.stringify({
              preset: preset.value,
              revision: names.find((item) => item.name === preset.value)?.revision,
              reason: reason.hidden ? '' : reason.value,
            }),
          });
          reason.value = '';
          showNotice(
            job.state === 'queued'
              ? '실행 요청을 대기열에 넣었습니다.'
              : '기존 작업 상태를 확인했습니다.',
          );
          await load({ quiet: true });
        }, submit),
      'primary',
    );
    return el('div', props, el('label', {}, '실행 구성', preset), reason, submit, allocation);
  }

  function workspaceRuns(work = {}) {
    const scope = getProfile();
    const storage = el('details', { class: 'task-details' }, el('summary', {}, '프로젝트 볼륨'));
    storage.addEventListener('toggle', () => {
      if (!storage.open) return;
      run(async () => {
        const result = await api('/api/v1/workspace/volumes');
        const rows = result.volumes.map((volume) =>
          el(
            'li',
            {},
            el('strong', {}, `${volume.preset} / ${volume.component}`),
            volume.workspace_active ? ' · Hub 작업에서 사용 중' : ' · Hub 작업 없음',
            volume.bytes == null
              ? ' · 용량 미확인'
              : ` · ${(volume.bytes / 1048576).toFixed(1)} MiB`,
            volume.status === 'partial' ? ' · 일부만 합산' : '',
            volume.path ? el('p', {}, el('code', {}, volume.path)) : ' · 기존 런타임 저장소',
          ),
        );
        const volumes = el(
          'div',
          { class: 'workspace-volumes' },
          rows.length
            ? el('ul', {}, rows)
            : !result.error && !result.partial
              ? el('p', {}, '아직 프로젝트 볼륨이 없습니다.')
              : null,
          result.partial
            ? el('p', {}, '목록이나 용량을 일부만 확인했습니다. 실제 사용량이 더 클 수 있습니다.')
            : null,
          result.error ? el('p', {}, '일부 프로젝트 폴더를 읽지 못했습니다.') : null,
        );
        storage.querySelector('.workspace-volumes')?.remove();
        storage.append(volumes);
      });
    });
    return el(
      'section',
      { class: 'section workspace-panel' },
      el('h2', { class: 'sr-only' }, '로컬 개발 환경과 작업'),
      scope !== 'global' && !work.policy?.auto_worker
        ? el(
            'p',
            { class: 'hint' },
            '수동 실행 모드입니다. 작업 관리자가 꺼져 있다면 공용 설정에서 자동 시작을 켜세요.',
          )
        : null,
      scope !== 'global' ? workspaceLaunch(work) : null,
      el('div', { id: 'workspace-live' }, workspaceLive(work)),
      settingsPanel(),
      monitorPanel(),
      scope !== 'global' ? storage : null,
    );
  }
  function renderProjectContext() {
    const scope = getProfile();
    const projects = getProjects();
    const shared = el('div', { 'aria-busy': 'true' }, el('p', {}, '공유 문서를 불러오는 중…'));
    const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body) });
    async function refresh() {
      shared.setAttribute('aria-busy', 'true');
      try {
        const records = await api('/api/v1/context');
        shared.replaceChildren(
          ...(records.length
            ? records.map((record) => {
                const details = el('details', {}, el('summary', {}, '공유한 본문 보기'));
                details.addEventListener('toggle', () => {
                  if (!details.open || details.querySelector('pre')) return;
                  run(async () => {
                    const doc = await api(
                      `/api/v1/context/read?id=${encodeURIComponent(record.id)}`,
                    );
                    details.append(el('pre', {}, doc.content));
                  });
                });
                const revoke = button(
                  '공유 철회',
                  () =>
                    run(async () => {
                      await post('/api/v1/context/revoke', { id: record.id });
                      await refresh();
                      showNotice('공유를 철회했습니다. 다음 조회부터 이 문서를 열 수 없습니다.');
                    }, revoke),
                  'small',
                );
                return el(
                  'article',
                  { class: 'connection' },
                  el('h3', {}, record.title),
                  el('p', {}, `${record.source} → ${record.target} · ${record.path}`),
                  record.summary ? el('p', {}, record.summary) : null,
                  el(
                    'small',
                    {},
                    `${new Date(record.published_at * 1000).toLocaleString('ko-KR')} 공유`,
                  ),
                  details,
                  scope === 'global' ? revoke : null,
                );
              })
            : [el('p', {}, '공유된 문서가 없습니다.')]),
        );
      } catch (error) {
        shared.replaceChildren(
          el('p', { role: 'alert' }, error.message),
          button('공유 목록 다시 불러오기', refresh, 'small'),
        );
      } finally {
        shared.removeAttribute('aria-busy');
      }
    }
    const options = () =>
      projects.map((item) => el('option', { value: item.id }, item.name || item.id));
    const source = el('select', { 'aria-label': '보내는 프로젝트' }, options());
    const target = el('select', { 'aria-label': '받는 프로젝트' }, options());
    target.selectedIndex = 1;
    const path = el('input', {
      'aria-label': '위키 문서 경로',
      placeholder: 'docs/wiki/auth.md',
    });
    const preview = el('div', { 'aria-live': 'polite' });
    for (const input of [source, target, path]) {
      input.addEventListener('input', () => preview.replaceChildren());
    }
    const inspect = button(
      '공유 미리보기',
      () =>
        run(async () => {
          preview.replaceChildren();
          const request = {
            source: source.value,
            target: target.value,
            path: path.value.trim(),
          };
          const doc = await post('/api/v1/context/preview', request);
          if (
            request.source !== source.value ||
            request.target !== target.value ||
            request.path !== path.value.trim()
          )
            return;
          const publish = button(
            '이 사본 공유',
            () =>
              run(async () => {
                await post('/api/v1/context/publish', {
                  source: doc.source,
                  target: doc.target,
                  path: doc.path,
                  sha256: doc.sha256,
                  preview_id: doc.id,
                });
                preview.replaceChildren();
                await refresh();
                showNotice(`${doc.target} 프로젝트에 문서를 공유했습니다.`);
              }, publish),
            'primary',
          );
          preview.replaceChildren(
            el('h3', {}, doc.title),
            el('p', {}, `${doc.source} → ${doc.target} · ${doc.path}`),
            el('pre', {}, doc.content),
            publish,
          );
        }, inspect),
      'small',
    );
    const files = el('div', { 'aria-live': 'polite' });
    const measure = button(
      '파일 용량 확인',
      () =>
        run(async () => {
          const usage = await api('/api/v1/workspace/files');
          const labels = {
            '.local/checkpoints': '체크포인트',
            '.local/sessions': '세션 메모',
            '.local/wiki': '개인 위키',
            '.local/worktrees': 'Git worktree',
            '.local/joongi-workspace/volumes': '프로젝트 볼륨',
          };
          files.replaceChildren(
            el(
              'ul',
              {},
              Object.entries(usage).map(([key, value]) =>
                el(
                  'li',
                  {},
                  `${labels[key] || key} · ${(value.bytes / 1048576).toFixed(1)} MiB${value.partial ? ' · 일부만 합산' : ''}`,
                ),
              ),
            ),
          );
        }, measure),
      'small',
    );
    replacePage(
      title('프로젝트 자료', '공유한 위키 문서를 확인하고 프로젝트 파일의 저장 공간을 살펴보세요.'),
      scope === 'global'
        ? el(
            'section',
            { class: 'section' },
            el('h2', {}, '다른 프로젝트와 위키 공유'),
            projects.length < 2
              ? el('p', {}, '공유하려면 프로젝트 범위에서 프로젝트를 두 개 이상 등록하세요.')
              : el(
                  'div',
                  {},
                  el(
                    'p',
                    {},
                    'docs/wiki 바로 아래의 Markdown 파일을 고르세요. 검토한 사본을 지정한 프로젝트에만 공개합니다.',
                  ),
                  el(
                    'div',
                    { class: 'form-grid' },
                    el('label', {}, '보내는 프로젝트', source),
                    el('label', {}, '받는 프로젝트', target),
                    el('label', {}, '위키 문서 경로', path),
                  ),
                  inspect,
                  preview,
                ),
          )
        : el(
            'section',
            { class: 'section' },
            el('h2', {}, '로컬 파일'),
            el('p', {}, '현재 선택한 프로젝트 폴더의 기록과 볼륨 크기를 확인합니다.'),
            measure,
            files,
          ),
      el(
        'section',
        { class: 'section' },
        el('h2', {}, scope === 'global' ? '현재 공유 중인 문서' : '다른 프로젝트에서 받은 문서'),
        shared,
      ),
    );
    refresh();
  }

  return { workspaceRuns, workspaceLaunch, refreshWorkspaceLive, renderProjectContext };
};
