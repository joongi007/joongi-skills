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
  hasHub,
  getProjects,
}) => {
  const jobResources = (resources = {}) =>
    [
      resources.cpu_millicores == null ? null : `CPU ${resources.cpu_millicores / 1000}코어`,
      resources.memory_mib == null ? null : `메모리 ${resources.memory_mib} MiB`,
      resources.disk_mib == null ? null : `디스크 ${resources.disk_mib} MiB`,
      resources.gpu_slots ? `GPU ${resources.gpu_slots}슬롯` : null,
    ]
      .filter(Boolean)
      .map((part) => part.replaceAll(' ', '\u00a0'))
      .join(' · ');

  const orderNames = {
    fair: '기본 순서',
    protected: '오래 기다린 작업 보호',
    fifo: '접수 순',
    short: '짧은 작업부터',
    area: '실행 시간과 메모리의 곱이 작은 순',
    long: '긴 작업부터',
  };

  function duration(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) return '미확인';
    const total = Math.round(seconds * 1000);
    const hours = Math.floor(total / 3600000);
    const minutes = Math.floor((total % 3600000) / 60000);
    const rest = (total % 60000) / 1000;
    return [hours && hours + '시간', minutes && minutes + '분', (rest || !total) && rest + '초']
      .filter(Boolean)
      .join(' ');
  }

  const columnHeaders = (headers) =>
    el(
      'thead',
      {},
      el(
        'tr',
        {},
        headers.map((text) => el('th', { scope: 'col' }, text)),
      ),
    );

  function requestedCapacity(request, available, planned) {
    const quantities = [
      ['cpu_millicores', 'CPU', (n) => n / 1000 + '코어'],
      ['memory_mib', '메모리', (n) => n + ' MiB'],
      ['disk_mib', '디스크', (n) => n + ' MiB'],
      ['gpu_slots', 'GPU', (n) => n + '슬롯'],
    ];
    return el(
      'table',
      { 'aria-label': '작업 요청량과 현재 가용량' },
      columnHeaders(
        planned ? ['자원', '요청량', '배정 예정', '가용량'] : ['자원', '요청량', '가용량'],
      ),
      el(
        'tbody',
        {},
        quantities
          .filter(([key]) => request[key] > 0)
          .map(([key, name, format]) =>
            el(
              'tr',
              {},
              el('th', { scope: 'row' }, name),
              el('td', {}, format(request[key])),
              planned ? el('td', {}, format(planned[key])) : null,
              el('td', {}, available?.[key] == null ? '미확인' : format(available[key])),
            ),
          ),
      ),
    );
  }

  function scheduleInfo(job) {
    const schedule = job.schedule;
    const { available, forecast, protect_after_seconds: threshold } = schedule;
    const protection = schedule.protected
      ? '보호 중'
      : threshold > 0
        ? '보호 전 · 기준 ' + duration(threshold)
        : '보호 꺼짐';
    const confident =
      ['medium', 'high'].includes(forecast?.confidence) &&
      Number.isFinite(forecast.earliest_seconds) &&
      Number.isFinite(forecast.latest_seconds) &&
      forecast.earliest_seconds >= 0 &&
      forecast.latest_seconds >= forecast.earliest_seconds;
    const data = el(
      'div',
      { class: 'queue-comparison' },
      requestedCapacity(job.allocation, available, schedule.adaptive_allocation),
    );
    const details = el(
      'details',
      { class: 'queue-info', 'data-disclosure': 'queue:' + job.id },
      el(
        'summary',
        {},
        '요청량과 가용량' + (confident ? ' · 순서 비교' : '') + ' · ' + job.backend,
      ),
      data,
    );
    if (confident) {
      const comparison = el('div');
      const estimates = [];
      if (Number.isFinite(forecast.estimated_seconds))
        estimates.push('실행 시간 ' + duration(forecast.estimated_seconds));
      if (Number.isFinite(forecast.estimated_memory_mib))
        estimates.push('최대 메모리 ' + forecast.estimated_memory_mib + ' MiB');
      if (estimates.length)
        comparison.append(el('p', {}, '이력 기반 추정 · ' + estimates.join(' · ')));
      if (
        Number.isFinite(forecast.shadow_wait_seconds) &&
        Object.hasOwn(orderNames, forecast.shadow_order)
      )
        comparison.append(
          el(
            'p',
            {},
            '순서 비교 · ' +
              orderNames[forecast.shadow_order] +
              ' · 예상 대기 ' +
              duration(forecast.shadow_wait_seconds) +
              (forecast.shadow_next ? ' · 다음 실행 후보' : ''),
          ),
          el('small', {}, '비교 결과는 실제 실행 순서와 자원 배정에 영향을 주지 않습니다.'),
        );
      if (comparison.childElementCount) data.append(comparison);
    }
    return [
      el(
        'p',
        { class: 'job-queue' },
        el('strong', {}, '대기 ' + duration(schedule.wait_seconds)),
        el('span', {}, '추월당한 횟수 ' + schedule.overtakes + '회'),
        el('span', {}, protection),
      ),
      el('p', { class: 'job-check' }, '다음 확인 · ' + schedule.next_check),
      el(
        'p',
        { class: 'job-wait' },
        confident
          ? '예상 시작 · ' +
              (forecast.earliest_seconds === 0
                ? '지금부터 ' + duration(forecast.latest_seconds) + ' 이내'
                : duration(forecast.earliest_seconds) +
                  '~' +
                  duration(forecast.latest_seconds) +
                  ' 후') +
              ' · 신뢰도 ' +
              (forecast.confidence === 'high' ? '높음' : '보통')
          : schedule.forecast_reason || '시작 시각은 정해지지 않았습니다.',
      ),
      details,
    ];
  }

  function queueStats(stats, scope) {
    if (!stats?.count) return null;
    const levels = {
      quick: '짧은 검사',
      affected: '영향 범위 검사',
      full: '전수 검사',
      service: '서비스',
    };
    const row = (label, item) =>
      el(
        'tr',
        {},
        el('th', { scope: 'row' }, label),
        el('td', {}, item.count),
        ['mean', 'p50', 'p95', 'max'].map((key) =>
          el('td', {}, item.wait_seconds ? duration(item.wait_seconds[key]) : '—'),
        ),
        el('td', {}, item.overtakes),
        el('td', {}, item.expired),
        el('td', {}, item.oom),
        el('td', {}, duration(item.elapsed_seconds)),
      );
    return el(
      'details',
      { class: 'queue-stats', 'data-disclosure': 'queue-stats' },
      el(
        'summary',
        {},
        '대기 통계 · 종료 ' +
          stats.count +
          '건 · ' +
          (stats.wait_seconds
            ? '평균 ' +
              duration(stats.wait_seconds.mean) +
              ' · P95 ' +
              duration(stats.wait_seconds.p95)
            : '예약된 작업 없음'),
      ),
      el(
        'div',
        {
          class: 'table-wrap',
          tabindex: '0',
          role: 'region',
          'aria-label': '프로젝트와 작업 종류별 대기 통계',
        },
        el(
          'table',
          {},
          columnHeaders([
            '프로젝트 / 종류',
            '종료',
            '평균 대기',
            'P50',
            'P95',
            '최대 대기',
            '추월',
            '만료',
            'OOM',
            '전체 소요 시간',
          ]),
          el(
            'tbody',
            {},
            row('전체', stats),
            stats.groups
              .filter((item) => scope === 'global' || item.profile === scope)
              .map((item) => row(item.profile + ' / ' + (levels[item.level] || item.level), item)),
          ),
        ),
      ),
      el(
        'p',
        {},
        stats.wait_seconds
          ? '대기 시간은 자원을 예약한 작업만 집계합니다. 그중 95%는 P95 이내에 자원을 배정받았습니다.'
          : '자원을 예약하기 전에 취소되거나 만료된 작업은 대기 시간 집계에서 제외합니다.',
      ),
      el(
        'p',
        {},
        'OOM은 메모리 부족으로 종료된 횟수입니다. 전체 소요 시간은 첫 요청부터 마지막 종료까지입니다.',
      ),
      Number.isFinite(stats.worker_cpu_ms)
        ? el('p', {}, '작업 관리자의 CPU 사용 시간 · ' + stats.worker_cpu_ms + ' ms')
        : null,
    );
  }

  function jobTimeline(job, reasons) {
    const record = job.timeline;
    const events = [
      [job.created, '요청 접수'],
      ...(record.changes || []).map(([time, reason]) => [
        time,
        reasons[reason] || '대기 조건 변경',
      ]),
      [record.reserved, '예약 확정'],
      [record.ready, '실행 준비 완료'],
      [record.terminal, record.reserved == null ? '요청 종료' : '작업 종료'],
      [record.reserved == null ? null : record.released, '자원 반환'],
    ];
    const intervals = [
      ['대기', record.wait_seconds],
      ['승인 대기', record.approval_seconds],
      ['실행 조건 충족 후 대기', record.dispatch_delay_seconds],
      ['절전', record.suspended_seconds],
    ].filter(([, value]) => Number.isFinite(value));
    return el(
      'div',
      { class: 'job-timeline' },
      el('p', {}, intervals.map(([name, value]) => name + ' ' + duration(value)).join(' · ')),
      el(
        'ol',
        { 'aria-label': '대기 및 실행 이력' },
        events
          .filter(([time]) => Number.isFinite(time))
          .sort(([a], [b]) => a - b)
          .map(([time, name]) => {
            const date = new Date(time * 1000);
            return el(
              'li',
              {},
              el('time', { datetime: date.toISOString() }, date.toLocaleString('ko-KR')),
              name,
            );
          }),
      ),
    );
  }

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
      manual_database: '수동 모드입니다. 소유자가 직접 DB를 임대하고 앱을 실행하세요.',
      resource_ownership_unconfirmed:
        '작업에 속한 자원인지 확인할 수 없어 정리와 할당 해제를 보류합니다.',
      kubernetes_resource_changed: 'k3s 리소스가 교체되었습니다. 다른 리소스는 남겨 두었습니다.',
      module_disabled: '필요한 모듈이 꺼져 있습니다.',
      policy_changed: '실행 전에 공용 정책이 바뀌었습니다. 자원 한도를 다시 확인하세요.',
      cluster_policy_unverified: 'k3s의 격리 정책을 검증할 수 없습니다.',
      network_probe_required: '관리자가 이 네임스페이스의 네트워크 격리를 다시 점검해야 합니다.',
      network_scope_mismatch: '네트워크 정책과 허용한 연결 목록이 다릅니다.',
      rbac_excessive: '전용 계정에 허용 범위를 넘는 권한이 있습니다.',
      node_metrics_stale: '노드 측정값이 오래되었습니다. metrics-server를 확인하세요.',
      node_capacity: '노드의 남은 자원이 부족합니다.',
      node_capacity_exceeded: '요청량이 노드의 전체 용량을 넘습니다.',
      namespace_quota_exceeded: '요청량이 네임스페이스의 전체 할당량을 넘습니다.',
      quota_unknown: '클러스터의 할당량을 다시 확인하는 중입니다.',
      node_metrics_unknown: '노드의 최신 측정값을 기다리는 중입니다.',
      namespace_quota: '네임스페이스의 남은 할당량이 부족합니다.',
      quota_missing: '네임스페이스에 필요한 ResourceQuota가 없습니다.',
      single_node_required: '로컬 단일 노드 클러스터를 사용하세요.',
      network_unverified: 'NetworkPolicy를 확인하지 못했습니다.',
      volume_scope_mismatch: '허용한 로컬 PV와 볼륨 권한이 일치하지 않습니다.',
      lease_released: '마지막 세션 또는 공유 서비스 사용이 끝났습니다.',
      awaiting_worker: '작업 관리자가 상태를 확인할 때까지 기다립니다.',
      awaiting_dispatch: '실행 조건을 충족해 자원 배정을 기다립니다.',
      waiting_for_protected_job: '오래 기다린 작업에 필요한 자원을 남겨 두고 있습니다.',
      memory_pressure: '메모리 부하가 높아 새 작업 실행을 보류했습니다.',
      swap_pressure: '스왑 사용량이 빠르게 변해 새 작업 실행을 보류했습니다.',
      io_pressure: '디스크 부하가 높아 새 작업 실행을 보류했습니다.',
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
    const jobs = work.jobs.filter((job) => scope === 'global' || job.profile === scope);
    const active = jobs.filter((job) => job.finished == null);
    const waiting = active
      .filter((job) => job.state === 'queued' && job.note === 'concurrency_limit')
      .sort((a, b) => a.created - b.created);
    const firstWaiter = waiting[0];
    const busy = active.filter(
      (job) => job.state !== 'queued' && !(work.policy.quick_slot && job.quick_slot),
    );
    const sameProject = busy.filter((job) => job.profile === firstWaiter?.profile);
    const occupied = sameProject.length >= work.policy.per_project ? sameProject : busy;
    const occupiedNames = occupied.slice(0, 2).map((job) => job.profile + ' / ' + job.name);
    const running = active.filter((job) => job.state === 'running');
    const queued = active.filter((job) => ['starting', 'queued'].includes(job.state));
    const accessible = active.filter((job) => job.endpoints?.length);
    const stat = (label, value, destination, description) => {
      const content = [el('small', {}, label), el('strong', {}, value)];
      if (!destination) return el('div', {}, content);
      const id = 'run-' + destination.id;
      return el(
        'button',
        {
          type: 'button',
          class: 'job-jump',
          'aria-controls': id,
          'aria-label': label + ' ' + value + '개 · ' + description,
          'data-jump': id + '-' + label,
          onClick: () => {
            const target = document.getElementById(id);
            target?.focus({ preventScroll: true });
            target?.scrollIntoView({ block: 'center' });
          },
        },
        content,
      );
    };
    const summary = el(
      'div',
      { class: 'resource-overview', 'aria-label': '실행 현황' },
      stat('실행 중', running.length, running[0], '실행 중인 작업 보기'),
      stat('시작·대기', queued.length, firstWaiter || queued[0], '대기 작업 보기'),
      stat(
        '접속 주소',
        accessible.reduce((n, j) => n + j.endpoints.length, 0),
        accessible[0],
        '주소 보기',
      ),
      stat('연결 종료 시 자동 중지', work.policy.agent_sessions ? '켜짐' : '꺼짐'),
    );
    const rank = { cleaning: 0, running: 1, starting: 2, queued: 3 };
    const rows = jobs
      .slice()
      .sort(
        (a, b) =>
          (rank[a.state] ?? 4) - (rank[b.state] ?? 4) ||
          (a.state === 'queued' ? a.created - b.created : 0),
      )
      .map((job) => {
        const details = el(
          'details',
          { class: 'task-details workspace-run-details' },
          el('summary', {}, '실행 기록'),
        );
        details.addEventListener('toggle', () => {
          if (!details.open || details.querySelector('pre') || details.hasAttribute('aria-busy'))
            return;
          run(async () => {
            details.setAttribute('aria-busy', 'true');
            try {
              const result = await api(`/api/v1/workspace?id=${encodeURIComponent(job.id)}`);
              if (result.timeline) details.append(jobTimeline(result, reasons));
              details.append(el('pre', {}, result.log || '저장된 로그가 없습니다.'));
            } finally {
              details.removeAttribute('aria-busy');
            }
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
          {
            class: 'connection',
            id: 'run-' + job.id,
            tabindex: '-1',
            'data-job': job.id,
            'data-state': job.state,
          },
          el(
            'div',
            { class: 'connection-head' },
            el('h3', {}, `${job.profile} / ${job.name}`),
            badge(statuses[job.state] || job.state),
          ),
          job.steps ? el('p', { class: 'job-steps' }, job.steps.join(' → ')) : null,
          job.state === 'queued' && job.schedule
            ? null
            : el(
                'small',
                {},
                `${job.backend} · ${job.started == null ? '요청' : '예약'} ${jobResources(job.allocation)}`,
              ),
          job.usage
            ? el('p', { class: 'job-meter' }, '최근 실측 · ' + jobResources(job.usage))
            : null,
          job.quick_slot ? badge('짧은 검사 추가 실행') : null,
          job.queued_before > 0
            ? el(
                'p',
                { class: 'job-wait' },
                '같은 프로젝트에서 먼저 요청한 대기 작업 ' + job.queued_before + '개',
              )
            : null,
          job.note
            ? el(
                'p',
                { class: 'job-reason' },
                (job.failed_step || job.waiting_step
                  ? (job.failed_step || job.waiting_step) + ' · '
                  : '') +
                  ((job.note === 'waiting_for_protected_job' && job.guidance) ||
                    reasons[job.note] ||
                    job.guidance ||
                    job.note),
              )
            : null,
          job.guidance &&
            reasons[job.note] &&
            (job.note.endsWith('_budget') ||
              ['namespace_quota', 'node_capacity', 'concurrency_limit', 'cleanup_retry'].includes(
                job.note,
              ))
            ? el('p', { class: 'job-guidance' }, job.guidance)
            : null,
          job.state === 'queued' && job.schedule ? scheduleInfo(job) : null,
          job.cleanup === 'released'
            ? el(
                'p',
                { class: 'job-reclaimed' },
                job.retained_pv
                  ? '실행 자원과 임시 PVC 반납 · PV와 파일 보관'
                  : job.retains_data
                    ? '실행 자원 반납 · 저장 데이터 보관'
                    : '일회용 자원 회수 완료',
              )
            : job.cleanup === 'preserved'
              ? el('p', {}, '교체된 자원은 그대로 두었습니다.')
              : job.cleanup === 'pending'
                ? el('p', {}, '회수 확인 전까지 계속 예약됩니다.')
                : job.retains_data
                  ? el(
                      'p',
                      {},
                      job.retained_pv
                        ? '중지하면 임시 PVC를 반납하고 PV와 파일은 보관합니다.'
                        : '중지 후에도 저장 데이터를 보관합니다.',
                    )
                  : null,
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
        'p',
        { class: 'job-limit' },
        '동시 실행 한도 · 전체 ' +
          work.policy.parallel +
          '개 / 프로젝트당 ' +
          work.policy.per_project +
          '개' +
          (work.policy.quick_slot ? ' · 예산 안에서 짧은 검사 1개 추가 가능' : '') +
          (work.policy.scheduling ? ' · ' + orderNames[work.policy.scheduling] : '') +
          (work.policy.shadow ? ' · 실행 순서 비교 켜짐' : ''),
      ),
      el(
        'div',
        { class: 'connection-head' },
        available
          ? el('p', {}, `더 쓸 수 있는 자원 · ${jobResources(available)}`)
          : el(
              'p',
              {},
              reasons[work.capacity?.error] ||
                '작업 관리자가 자원 여유를 아직 확인하지 않았습니다.',
            ),
        scope === 'global' && work.enabled ? pause : null,
      ),
      firstWaiter && occupied.length && !work.policy.pause_new
        ? el(
            'p',
            { class: 'job-wait-summary' },
            `${firstWaiter.profile} / ${firstWaiter.name} 대기 중 · 현재 ${occupiedNames.join(', ')}${occupied.length > 2 ? ' 외 ' + (occupied.length - 2) + '개' : ''} 작업이 자리를 사용 중입니다.` +
              (firstWaiter.schedule ? '' : ' 시작 시각은 정해지지 않았습니다.'),
          )
        : null,
      work.policy.pause_new ? el('p', {}, '새 작업 일시 중지 중') : null,
      work.checkout_changed
        ? el(
            'p',
            { role: 'status', class: 'job-wait-summary' },
            work.guidance + ' 설정과 제안에서 경로와 명령을 확인한 뒤 다시 저장하세요.',
          )
        : null,
      work.input_cleanup_pending
        ? el(
            'p',
            { role: 'status' },
            '검사 파일을 정리하지 못했습니다. inputs 폴더의 소유자와 권한을 확인하세요. 다음 변경 때 다시 시도합니다.',
          )
        : null,
      work.maintenance?.state === 'completed'
        ? el('p', {}, `최근 정리에서 이미지 ${work.maintenance.removed_images}개를 제거했습니다.`)
        : null,
      active.length
        ? el('div', {}, rows.slice(0, active.length))
        : el('p', {}, '실행 중인 작업이 없습니다.'),
      queueStats(work.queue_stats, scope),
      rows.length > active.length
        ? el(
            'div',
            { class: 'workspace-history' },
            el('h3', {}, '종료한 작업 ' + (rows.length - active.length) + '개'),
            rows.slice(active.length, active.length + 2),
            rows.length > active.length + 2
              ? el(
                  'details',
                  { class: 'older-jobs' },
                  el('summary', {}, '이전 기록 ' + (rows.length - active.length - 2) + '개'),
                  rows.slice(active.length + 2),
                )
              : null,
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
    const older = next.querySelector('.older-jobs');
    if (older) older.open = !!live.querySelector('.older-jobs[open]');
    // Queue details must keep updating even while expanded.
    const panels = new Map(
      [...next.querySelectorAll('details[data-disclosure]')].map((node) => [
        node.dataset.disclosure,
        node,
      ]),
    );
    let restoreFocus;
    let scroll;
    for (const old of live.querySelectorAll('details[data-disclosure]')) {
      const fresh = panels.get(old.dataset.disclosure);
      if (!fresh) continue;
      fresh.open = old.open;
      if (old.contains(focused))
        restoreFocus = fresh.querySelector(focused.matches('summary') ? 'summary' : '.table-wrap');
      const table = old.querySelector('.table-wrap');
      if (table && table.scrollLeft)
        scroll = [fresh.querySelector('.table-wrap'), table.scrollLeft];
    }
    const jump = focused?.dataset.jump;
    const row = focused?.dataset.job;
    live.replaceChildren(...next.children);
    if (scroll?.[0]) scroll[0].scrollLeft = scroll[1];
    restoreFocus?.focus({ preventScroll: true });
    if (jump || row) {
      const target = [...live.querySelectorAll('[data-jump], [data-job]')].find((node) =>
        jump ? node.dataset.jump === jump : node.dataset.job === row,
      );
      target?.focus({ preventScroll: true });
    }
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
      throttling_unknown: 'CPU 제한 측정 불가',
      restarted: '컨테이너 재시작',
      oom_killed: '메모리 부족으로 종료',
      metrics_stale: '최근 측정값 없음',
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
            ? 'Hub와 Compose·k3s 작업의 자원 사용량, 작업 대기 이력을 이 기기에 기록합니다. JVM 힙과 컨테이너 전체 메모리는 다릅니다.'
            : '공용 범위의 설정과 제안에서 자원 실측을 켜면 CPU와 메모리 사용량, 작업 대기 이력을 확인할 수 있습니다.',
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
            body: JSON.stringify({
              service: service.service,
              revision: service.revision,
              action,
            }),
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
            '측정값이 없습니다. 작업 관리자와 서비스를 실행한 뒤 통계를 새로고침하세요. k3s는 metrics-server가 필요합니다.',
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
        for (const pod of item.pods || []) {
          const details = el(
            'details',
            { class: 'pod-stats' },
            el('summary', {}, pod.name + ' / ' + pod.container),
          );
          for (const [key, s] of Object.entries(pod.stats)) {
            details.append(
              el(
                'p',
                {},
                el('strong', {}, names[key] || key),
                ' · 최소 ' +
                  s.min +
                  ' · 평균 ' +
                  s.mean +
                  ' · P50 ' +
                  s.p50 +
                  ' · P95 ' +
                  s.p95 +
                  ' · 최대 ' +
                  s.max,
              ),
            );
          }
          if (pod.flags.length)
            details.append(el('small', {}, pod.flags.map((f) => flags[f] || f).join(', ')));
          card.append(details);
        }
        card.append(
          el(
            'p',
            {},
            item.recommended
              ? '다음 실행 권장량 · ' + jobResources(item.recommended)
              : '추천 보류 · ' +
                  (item.flags.map((f) => flags[f] || f).join(', ') ||
                    '단일 컨테이너와 복제본 1개에서 지원합니다.'),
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

  const databaseImages = {
    postgres17:
      'postgres:17.12-alpine@sha256:a77aa70e641402a21411b92b721c58d10f23b50ae5fdd2333efd22d166e1e5f7',
    valkey8:
      'valkey/valkey:8.1.11-alpine@sha256:2602ace2be6569bc2bbb06f873776516ab9089821525be34f4305c67eb9db02a',
  };
  const pythonImage =
    'python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e';
  const chooseValue = (label, choices) =>
    el(
      'select',
      { 'aria-label': label },
      Object.entries(choices).map(([value, text]) => el('option', { value }, text)),
    );
  const wsSettings = (body) =>
    api('/api/v1/workspace/settings', {
      method: 'POST',
      body: JSON.stringify(body),
    });

  function claimReview(target, scope, revision, id) {
    const result = el('div', { 'aria-live': 'polite' });
    const inspect = button(
      'PVC 해제 전 확인',
      () =>
        run(async () => {
          const ask = { target, revision, id };
          const view = await wsSettings({ ...ask, decision: 'inspect_claim' });
          if (scope !== getProfile() || !result.isConnected) return;
          const detach = button(
            '이 PVC 해제',
            () =>
              run(async () => {
                if (!result.isConnected || scope !== getProfile()) return;
                const done = await wsSettings({
                  ...ask,
                  decision: 'release_claim',
                  uid: view.uid,
                });
                if (scope !== getProfile() || !result.isConnected) return;
                if (done.status === 'detached') {
                  await load();
                  showNotice('PVC를 해제했습니다. PV와 원본 파일은 남아 있습니다.');
                }
              }, detach),
            'danger small',
          );
          result.replaceChildren(
            el(
              'p',
              {},
              view.namespace + ' / ' + view.claim + ' · ' + view.pv + ' · ' + view.pvc_mib + ' MiB',
            ),
            el('small', {}, 'PVC UID ' + view.uid),
            el('p', {}, view.notice),
            detach,
          );
        }, inspect),
      'small',
    );
    return el(
      'div',
      { class: 'claim-review' },
      el('strong', {}, target.preset + ' / ' + target.component),
      inspect,
      result,
    );
  }

  function importPreview(scope, useDraft) {
    const kind = chooseValue('파일 유형', {
      compose: 'Compose YAML',
      kubernetes: 'Kubernetes manifest',
      helm: 'Helm values',
    });
    const file = el('input', {
      'aria-label': '프로젝트 내 YAML 경로',
      placeholder: 'compose.yaml',
      autocomplete: 'off',
    });
    const result = el('div', { 'aria-live': 'polite' });
    const preview = button(
      '지원 설정 미리보기',
      () =>
        run(async () => {
          result.replaceChildren();
          const request = { format: kind.value, path: file.value.trim() };
          const view = await wsSettings({
            decision: 'import',
            import_file: request,
          });
          if (
            !result.isConnected ||
            scope !== getProfile() ||
            kind.value !== request.format ||
            file.value.trim() !== request.path
          )
            return;
          result.append(
            el('p', {}, view.notice),
            el(
              'p',
              {},
              '제외 항목 · ' +
                (view.excluded.join(', ') || '없음') +
                ' / 건너뛴 문서 ' +
                view.skipped_documents +
                '개',
            ),
            ...Object.entries(view.excluded_by_service || {}).flatMap(([preset, services]) =>
              Object.entries(services).map(([service, keys]) =>
                el(
                  'p',
                  {},
                  el('strong', {}, preset + ' / ' + service),
                  ' · 제외된 설정 ' + keys.join(', '),
                ),
              ),
            ),
            view.required.length
              ? el('p', {}, '추가로 입력할 항목 · ' + view.required.join(', '))
              : '',
            el('pre', {}, JSON.stringify(view.draft, null, 2)),
            button('초안을 편집기에 넣기', () => useDraft(view.draft), 'small'),
          );
        }, preview),
      'small',
    );
    kind.onchange = () => {
      file.placeholder = {
        compose: 'compose.yaml',
        kubernetes: 'deployment.yaml',
        helm: 'values.yaml',
      }[kind.value];
      result.replaceChildren();
    };
    file.oninput = () => result.replaceChildren();
    return el(
      'details',
      { class: 'import-preview' },
      el('summary', {}, '기존 YAML에서 설정 가져오기'),
      el(
        'p',
        {},
        '프로젝트 안의 파일에서 이미지와 자원 설정을 추출합니다. 기존 서비스와 파일은 변경하지 않습니다.',
      ),
      el(
        'div',
        { class: 'workspace-fields' },
        el('label', {}, '파일 유형', kind),
        el('label', {}, '프로젝트 내 YAML 경로', file),
      ),
      preview,
      result,
    );
  }
  function schedulingFields(grid, policy) {
    const order = chooseValue('대기 작업 실행 순서', {
      fair: orderNames.fair,
      protected: orderNames.protected,
    });
    order.value = policy.scheduling || 'fair';
    const delay = el('input', {
      type: 'number',
      min: 0,
      max: 86400,
      required: '',
      'aria-label': '보호 시작 기준 (초)',
      value: policy.aging_seconds ?? 0,
    });
    const pressure = el('input', {
      type: 'checkbox',
      'aria-label': '자원 압박 시 새 실행 보류',
    });
    pressure.checked = !!policy.pressure_guard;
    const shadow = el('input', {
      type: 'checkbox',
      'aria-label': '실행 순서 비교',
    });
    shadow.checked = !!policy.shadow;
    const reset = button(
      '대기 정책 기본값 복원',
      () => {
        order.value = 'fair';
        delay.value = '0';
        pressure.checked = false;
        shadow.checked = false;
        order.dispatchEvent(new Event('input', { bubbles: true }));
      },
      'small',
    );
    grid.append(
      el('h4', {}, '대기 정책'),
      el(
        'label',
        {},
        '대기 작업 실행 순서',
        order,
        el(
          'small',
          {},
          '보호를 켜면 대기 시간과 추월 횟수를 보고 오래 기다린 작업에 필요한 자원을 남겨 둡니다.',
        ),
      ),
      el(
        'label',
        {},
        '보호 시작 기준 (초)',
        delay,
        el(
          'small',
          {},
          '0(자동)이면 15분과 대기 기한의 1/4 중 짧은 쪽을 씁니다. 직접 입력한 값(1~86,400초)은 대기 기한의 절반까지만 적용합니다.',
        ),
      ),
      el(
        'label',
        {},
        pressure,
        ' 자원 압박 시 새 실행 보류',
        el('small', {}, '메모리·스왑·디스크 부하가 줄면 새 작업을 다시 시작합니다.'),
      ),
      el(
        'label',
        {},
        shadow,
        ' 실행 순서 비교',
        el(
          'small',
          {},
          '자원 실측을 켜면 실행 순서를 바꾸지 않고 예상 대기 시간을 비교할 수 있습니다. 실측을 끄면 비교도 꺼집니다.',
        ),
      ),
      el(
        'div',
        { class: 'queue-reset' },
        reset,
        el('small', {}, '위 네 항목만 기본값으로 되돌립니다. 설정 저장을 누르면 적용됩니다.'),
      ),
    );
    return () => {
      if (delay.checkValidity()) policy.aging_seconds = delay.valueAsNumber;
      else if (order.value === 'fair') delay.value = policy.aging_seconds;
      delay.disabled = order.value !== 'protected';
      shadow.disabled = !policy.observability;
      if (shadow.disabled) shadow.checked = false;
      policy.scheduling = order.value;
      policy.pressure_guard = pressure.checked;
      policy.shadow = shadow.checked;
    };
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
      if (!event.target.closest('.workspace-review, .import-preview')) dirty = true;
    });
    const pretty = (value) => JSON.stringify(value, null, 2);
    let generation = 0;
    async function read() {
      const id = ++generation;
      const { revision, current, pending, namespace_owner } = await api(endpoint);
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
          if (!global && decision === 'save' && scope === getProfile()) {
            const saved = Object.keys(change.presets || {});
            const launch = document.querySelector('.workspace-launch select');
            if (
              saved.length === 1 &&
              launch &&
              Array.from(launch.options).some((option) => option.value === saved[0])
            ) {
              launch.value = saved[0];
              launch.dispatchEvent(new Event('change'));
            }
          }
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
        if (pending.change.release_claim)
          return el(
            'section',
            { class: 'workspace-review' },
            el('h3', {}, 'PVC 해제 제안 · ' + scope),
            claimReview(pending.change.release_claim, scope, revision, pending.id),
            button('제안 거절', () => run(() => apply('reject'))),
          );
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
            const invalid = global && !grid.hidden && grid.querySelector('input:invalid');
            if (invalid) return invalid.reportValidity();
            if (!json.value) throw new Error('명령을 JSON 배열로 입력하세요.');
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
        drives.parentElement.append(
          el('small', {}, '가상 디스크와 프로젝트가 있는 드라이브를 입력하세요.'),
        );
        const auto = el('input', { type: 'checkbox' });
        auto.checked = policy.auto_worker;
        grid.append(el('label', {}, auto, ' 작업 접수 시 관리자 자동 시작'));
        const modules = [
          [
            'quick_slot',
            '짧은 검사 한 자리 추가',
            '같은 프로젝트의 서비스가 자리를 차지하면 10분 이내의 작은 검사를 하나 더 허용합니다. 공용 CPU·메모리 예산은 그대로입니다.',
          ],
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
          [
            'observability',
            '자원 실측',
            'Compose·k3s의 자원 사용량과 대기 이력을 이 기기에 기록합니다.',
          ],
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
        const updateSchedule = schedulingFields(grid, policy);
        const update = () => {
          for (const [key, check] of modules) policy[key] = check.checked;
          for (const [key, input] of inputs) policy[key] = Number(input.value);
          updateSchedule();
          auto.disabled = policy.agent_sessions;
          if (policy.agent_sessions) auto.checked = true;
          policy.windows_drives = drives.value
            .toUpperCase()
            .split(/[,\s]+/)
            .filter(Boolean);
          policy.auto_worker = auto.checked;
          json.value = pretty({ policy });
        };
        for (const [key, input] of inputs) {
          if (['per_project', 'parallel'].includes(key))
            input.addEventListener('input', () => {
              modules.find(([name]) => name === 'quick_slot')[1].checked = false;
            });
        }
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
        const select = (label, choices) => {
          const input = chooseValue(label, choices);
          grid.append(el('label', {}, label, input));
          return input;
        };
        const check = (label, note) => {
          const input = el('input', { type: 'checkbox' });
          grid.append(el('label', {}, input, label, note ? el('small', {}, note) : null));
          return input;
        };
        const visible = (show, ...inputs) => {
          for (const item of inputs) item.parentElement.hidden = !show;
        };
        const heading = (text) => {
          const h = el('h4', {}, text);
          grid.append(h);
          return h;
        };
        const name = field('구성 이름', Object.keys(presets).length ? '' : 'dev');
        const backend = select('실행 환경', {
          compose: 'Docker Compose',
          k3s: 'k3s · 로컬 단일 노드',
        });
        const purpose = select('작업 종류', {
          standard: '일반 실행',
          script: '키 없는 스크립트 검사',
          suite: 'DB·API 통합 테스트',
          ...(hasHub() ? { protected: '인증정보를 쓰는 격리 앱' } : {}),
          client: '공유 DB에 접속할 앱',
        });
        const kind = select('실행 유형', {
          service: '개발 서비스',
          job: '일회성 테스트',
        });
        const engine = select('공유 DB', {
          '': '사용 안 함',
          postgres17: 'PostgreSQL 17',
          valkey8: 'Valkey 8',
        });
        const language = select('스크립트 언어', {
          python: 'Python',
          node: 'Node.js',
        });
        const client = field('DB 제공 프로젝트 / 구성', '');
        client.placeholder = 'storage/devdb';
        const image = field('로컬 이미지', '');
        const command = field('명령 배열 (비우면 이미지 기본 명령)', '');
        command.placeholder = '["/app/server"]';
        const chainTitle = heading('DB → API → 테스트');
        const chain = ['DB', 'API'].map((label) => {
          const source = field(label + ' 이미지', '');
          const probe = field(label + ' 준비 확인 명령', '');
          probe.placeholder = '["/app/ready"]';
          return [source, probe];
        });
        const detail = el('p', { class: 'hint' });
        grid.append(detail);
        const kubeTitle = heading('클러스터 연결');
        const kubeInfo = el(
          'p',
          { class: 'hint' },
          '관리자가 준비한 전용 계정을 사용합니다. 네임스페이스에 지정할 프로젝트 ID는 ',
          el('code', {}, namespace_owner),
          '입니다.',
        );
        grid.append(kubeInfo);
        const kubeconfig = field('kubeconfig 절대 경로', '');
        kubeconfig.placeholder = '/home/user/.kube/joongi-dev.yaml';
        const context = field('컨텍스트', '');
        const namespace = field('네임스페이스', '');
        namespace.placeholder = 'joongi-dev';
        heading('실행 한도');
        const cpu = field('CPU (1000m = 1 CPU)', 500, 'number');
        const memory = field('메모리 (MiB)', 512, 'number');
        const disk = field('임시 저장소 상한 (MiB)', 512, 'number');
        const seconds = field('실행 시간 (초)', 3600, 'number');
        const replicas = field('복제본 수', 1, 'number');
        const gpu = check('GPU 1개 요청');
        const reqTitle = heading('컨테이너별 requests · 비우면 상한과 동일');
        const reqCpu = field('CPU 요청량 (m)', '', 'number');
        const reqMem = field('메모리 요청량 (MiB)', '', 'number');
        const reqDisk = field('임시 저장소 요청량 (MiB)', '', 'number');
        const connections = heading('접속과 데이터');
        const port = field('컨테이너 포트 (선택)', '', 'number');
        const hostPort = field('로컬 포트 (비우면 자동 배정)', '', 'number');
        const hostname = field('로컬 도메인 (선택)', '');
        hostname.placeholder = 'app.localhost';
        const peers = field('함께 쓸 프로젝트 ID (쉼표로 구분)', '');
        const rls = check('한 테이블을 공유하고 RLS로 분리', '기본값은 프로젝트별 DB입니다.');
        const table = field('공유 테이블', 'messages');
        const tenant = field('테넌트 열', 'tenant_id');
        const mount = field('데이터 경로 (선택)', '');
        mount.placeholder = '/data';
        const claim = field('PVC 이름', '');
        const storage = field('PVC 용량 (MiB)', 512, 'number');
        const policy = select('PVC 관리', {
          existing: '기존 PVC 연결',
          retain: '생성 후 유지',
          temporary: '종료 시 PVC만 해제',
        });
        const pv = field('미리 준비한 로컬 PV 이름', '');
        const pvHint = el(
          'p',
          { class: 'hint' },
          'PVC를 해제해도 원본 파일과 PV는 남습니다. 재사용은 관리자가 준비해야 합니다.',
        );
        grid.append(pvHint);
        const keep = check('상시 실행', '직접 중지할 때까지 시간 제한을 적용하지 않습니다.');
        const adaptive = check('실측 권장량으로 실행');
        let ordinaryImage = '';
        function update() {
          const kube = backend.value === 'k3s';
          const basic = purpose.value === 'standard';
          const script = purpose.value === 'script';
          const db = basic && !!engine.value;
          const pg = db && engine.value === 'postgres17';
          const suite = purpose.value === 'suite';
          const mode = script || suite ? 'job' : db ? 'service' : kind.value;
          const service = mode === 'service';
          const open = basic && service;
          const data = db
            ? pg
              ? '/var/lib/postgresql/data'
              : '/data'
            : open
              ? mount.value.trim()
              : '';
          const pvc = kube && !!data;
          const exposed = db ? (pg ? 5432 : 6379) : open ? Number(port.value) : 0;
          const sharing = db || (open && !!peers.value.trim());
          const running =
            open && !sharing && !(pvc && policy.value === 'temporary') && !gpu.checked;
          const copies = kube && service && !data && basic;
          const adapt = basic && !sharing && (!copies || Number(replicas.value) === 1);
          visible(basic, engine);
          visible(!script && !db && !suite, kind);
          chainTitle.hidden = !suite;
          visible(suite, ...chain.flat());
          for (const [source] of chain)
            source.placeholder = kube ? 'image@sha256:…' : 'image:local';
          visible(script, language);
          visible(purpose.value === 'client', client);
          visible(!db && !script, command);
          image.placeholder = (basic && !db) || (suite && !kube) ? 'my-app:dev' : 'image@sha256:…';
          detail.textContent = suite
            ? '위 로컬 이미지가 마지막 검사를 실행합니다. DB와 API는 각 이미지의 기본 명령으로 시작하고 준비 확인 명령이 성공하면 다음 단계로 넘어갑니다. 한도는 컨테이너 하나당 적용되며 세 개의 자원을 함께 예약합니다. ' +
              (kube
                ? '같은 Pod에서 localhost로 연결합니다. 관리자가 --steps를 활성화해야 합니다.'
                : '내부망에서 db와 api라는 이름으로 연결합니다.')
            : script
              ? '스크립트는 요청할 때마다 입력합니다. 외부 통신, 프로젝트 파일, 키 없이 실행합니다.'
              : db
                ? '해당 digest의 공식 이미지를 미리 준비하세요. 비밀번호는 Hub가 생성합니다.'
                : purpose.value === 'client'
                  ? '실행 전 제공 프로젝트의 DB 사용권을 받아야 합니다. 접속 파일은 지정한 앱에만 연결됩니다.'
                  : basic
                    ? '여러 컨테이너를 함께 실행하려면 아래에서 JSON을 편집하세요.'
                    : '저장 후 인증정보에서 이 구성과 키를 연결하세요. 키 원문은 여기에 입력하지 마세요.';
          kubeTitle.hidden = kubeInfo.hidden = reqTitle.hidden = !kube;
          visible(kube, kubeconfig, context, namespace, disk, reqCpu, reqMem, reqDisk);
          visible(copies, replicas);
          visible(basic && !db, gpu);
          visible(!running || !keep.checked, seconds);
          connections.hidden = !open;
          visible(open && !db, port, mount);
          visible(open && !!exposed, hostPort);
          visible(open && !!exposed && !db, hostname);
          visible(open, peers);
          visible(pg, rls);
          visible(pg && rls.checked, table, tenant);
          visible(pvc, claim, storage, policy);
          policy.querySelector('option[value=temporary]').disabled = db;
          if (db && policy.value === 'temporary') policy.value = 'retain';
          visible(pvc && policy.value !== 'existing', pv);
          pvHint.hidden = !pvc;
          visible(running, keep);
          visible(adapt, adaptive);
          const unit = {
            image: image.value.trim(),
            cpu_millicores: Number(cpu.value),
            memory_mib: Number(memory.value),
          };
          const spec = {
            backend: backend.value,
            kind: mode,
            components: db ? { db: unit } : { app: unit },
          };
          if (!running || !keep.checked) spec.seconds = Number(seconds.value);
          if (kube) {
            Object.assign(spec, {
              context: context.value.trim(),
              namespace: namespace.value.trim(),
              kubeconfig: kubeconfig.value.trim(),
            });
            unit.disk_mib = Number(disk.value);
            if (copies) unit.replicas = Number(replicas.value);
            const requests = {};
            for (const [k, input] of Object.entries({
              cpu_millicores: reqCpu,
              memory_mib: reqMem,
              disk_mib: reqDisk,
            }))
              if (input.value) requests[k] = Number(input.value);
            if (Object.keys(requests).length) unit.requests = requests;
            if (pvc) {
              Object.assign(unit, {
                claim: claim.value.trim(),
                pvc_mib: Number(storage.value),
                pvc_policy: policy.value,
              });
              if (policy.value !== 'existing') unit.pv = pv.value.trim();
            }
          } else if (!basic && !suite) spec.network = 'none';
          if (script) spec.script_language = language.value;
          if (purpose.value === 'client') spec.database_client = client.value.trim();
          if (basic && !db && gpu.checked) spec.gpu = true;
          if (exposed) {
            unit.port = exposed;
            unit.host_port = hostPort.value ? Number(hostPort.value) : 'auto';
            if (!db && hostname.value.trim()) unit.hostname = hostname.value.trim();
          }
          if (data) unit.data = data;
          if (db) spec.database = engine.value;
          if (pg && rls.checked)
            spec.rls = {
              table: table.value.trim(),
              tenant_column: tenant.value.trim(),
            };
          if (sharing)
            spec.share_with = peers.value
              .split(',')
              .map((v) => v.trim())
              .filter(Boolean);
          if (running && keep.checked) spec.keep_running = true;
          if (adapt && adaptive.checked) spec.adaptive = true;
          if (!db && !script && command.value.trim()) {
            try {
              unit.command = JSON.parse(command.value);
            } catch {
              json.value = '';
              return;
            }
          }
          if (suite) {
            spec.steps = ['db', 'api', 'test'];
            spec.components = {};
            for (const [i, [source, probe]] of chain.entries()) {
              let ready;
              try {
                ready = JSON.parse(probe.value);
              } catch {
                json.value = '';
                return;
              }
              const dependency = { ...unit, image: source.value.trim(), ready };
              delete dependency.command;
              spec.components[spec.steps[i]] = dependency;
            }
            spec.components.test = unit;
          }
          json.value = pretty({ presets: { [name.value.trim()]: spec } });
        }
        for (const input of [kind, purpose, engine, language])
          input.addEventListener('change', () => {
            const script = purpose.value === 'script';
            const db = purpose.value === 'standard' && engine.value;
            if (input !== kind) {
              if (
                image.value !== pythonImage &&
                !Object.values(databaseImages).includes(image.value)
              )
                ordinaryImage = image.value;
              image.value = db
                ? databaseImages[engine.value]
                : script
                  ? language.value === 'python'
                    ? pythonImage
                    : ''
                  : ordinaryImage;
            }
            seconds.value =
              script || purpose.value === 'suite' || (!db && kind.value === 'job') ? 600 : 3600;
            update();
          });
        grid.addEventListener('input', update);
        body.append(
          importPreview(scope, (draft) => {
            if (
              scope !== getProfile() ||
              (dirty && json.value && !window.confirm('편집 중인 설정을 가져온 초안으로 바꿀까요?'))
            )
              return;
            choose.value = '';
            grid.hidden = true;
            advanced.open = true;
            dirty = true;
            json.value = pretty(draft);
            json.focus();
          }),
        );
        const retain = el('details', {}, el('summary', {}, '보존한 PVC 관리'));
        for (const [preset, spec] of Object.entries(presets))
          for (const [component, u] of Object.entries(spec.components)) {
            if (u.pvc_policy === 'retain')
              retain.append(claimReview({ preset, component }, scope, revision));
          }
        if (retain.children.length > 1) body.append(retain);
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
      body.append(grid);
      if (!global)
        body.append(
          el(
            'p',
            { class: 'hint' },
            '포트를 자동 배정하려면 자동 포트를, DB를 공유하려면 공용 인프라도 켜세요. 설정에는 비밀번호와 토큰을 입력하지 마세요.',
          ),
        );
      body.append(advanced, save);
    }
    panel.addEventListener('toggle', () => {
      if (panel.open && !body.hasAttribute('aria-busy')) run(read);
    });
    return panel;
  }

  function workspaceLaunch(work = {}) {
    const names = work.presets || [];
    const props = {
      class: 'workspace-launch',
      'data-presets': JSON.stringify(names),
    };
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
    const scope = getProfile();
    const script = el('textarea', {
      rows: 6,
      'aria-label': '격리 검사 스크립트',
      autocomplete: 'off',
      spellcheck: 'false',
      maxlength: 32768,
    });
    const lang = el('span');
    const scriptBox = el(
      'label',
      { class: 'job-script' },
      lang,
      script,
      el(
        'small',
        {},
        '코드만 입력하세요. 32 KiB까지 지원하며 키와 외부 통신 없이 실행합니다. 결과는 성공 또는 실패로 확인합니다.',
      ),
    );
    const cpu = el('input', {
      type: 'number',
      min: 100,
      'aria-label': '실행 CPU 상한 (m)',
    });
    const memory = el('input', {
      type: 'number',
      min: 64,
      'aria-label': '실행 메모리 상한 (MiB)',
    });
    const budget = el(
      'details',
      { class: 'job-budget' },
      el('summary', {}, '이번 실행의 자원 상한 낮추기'),
      el(
        'div',
        { class: 'workspace-fields' },
        el('label', {}, 'CPU (m)', cpu),
        el('label', {}, '메모리 (MiB)', memory),
      ),
    );
    const sensitive = el('input', { type: 'checkbox' });
    const intent = el('span');
    const consent = el('label', { class: 'job-confirm' }, sensitive, intent);
    function summarizeLimits() {
      const selected = names.find((item) => item.name === preset.value);
      if (!selected) {
        allocation.textContent = '';
        return;
      }
      const total = { ...selected.resources };
      const copies = Object.values(selected.components || {})[0]?.replicas || 1;
      const parts = [selected.backend === 'compose' ? 'Compose' : 'k3s'];
      if (!budget.hidden) {
        if (cpu.value) total.cpu_millicores = Number(cpu.value) * copies;
        if (memory.value) total.memory_mib = Number(memory.value) * copies;
      }
      if (selected.steps) parts.push(selected.steps.join(' → '), '완료 후 함께 정리');
      parts.push('이번 실행 상한', jobResources(total));
      if (selected.keep_running) parts.push('상시 실행');
      else if (selected.seconds) parts.push('최대 ' + selected.seconds + '초');
      if (Object.values(selected.ports || {}).includes('auto')) parts.push('포트 자동 배정');
      allocation.textContent = parts.join(' · ');
    }
    let requestId;
    for (const input of [reason, cpu, memory, script])
      input.addEventListener('input', () => {
        requestId = null;
        if (input === cpu || input === memory) summarizeLimits();
      });
    const setReasonVisibility = () => {
      const selected = names.find((item) => item.name === preset.value);
      reason.hidden = selected?.level !== 'full';
      requestId = null;
      budget.open = false;
      budget.hidden = !selected?.limits_supported;
      const component = Object.values(selected?.components || {})[0] || {};
      for (const [key, input] of [
        ['cpu_millicores', cpu],
        ['memory_mib', memory],
      ]) {
        input.value = '';
        if (component[key]) {
          input.max = input.placeholder = String(component[key]);
          input.min = String(
            Math.max(key === 'cpu_millicores' ? 100 : 64, component.requests?.[key] || 0),
          );
        }
      }
      scriptBox.hidden = !selected?.script_language;
      script.value = '';
      lang.textContent =
        (selected?.script_language === 'node' ? 'Node.js' : 'Python') + ' 격리 검사 스크립트';
      consent.hidden = !(selected?.credential_delivery || selected?.database_client);
      sensitive.checked = false;
      intent.textContent = selected?.database_client
        ? '이 앱에 ' + selected.database_client + ' 접속 파일을 연결합니다.'
        : '이번 실행에서만 이 앱에 연결된 인증정보를 파일로 제공합니다.';
      summarizeLimits();
    };
    preset.addEventListener('change', () => {
      reason.value = '';
      setReasonVisibility();
    });
    setReasonVisibility();
    const submit = button(
      '실행 요청',
      () =>
        run(async () => {
          if (scope !== getProfile() || !preset.isConnected) return;
          if (!consent.hidden && !sensitive.checked)
            throw new Error('앱에 인증정보를 제공할지 확인하세요.');
          if (!scriptBox.hidden && !script.value.trim())
            throw new Error('실행할 검사 코드를 입력하세요.');
          const limits = {};
          if (!budget.hidden) {
            for (const input of [cpu, memory])
              if (!input.checkValidity()) {
                budget.open = true;
                input.reportValidity();
                return;
              }
            if (cpu.value) limits.cpu_millicores = Number(cpu.value);
            if (memory.value) limits.memory_mib = Number(memory.value);
          }
          const id = (requestId ||= crypto.randomUUID());
          const job = await api('/api/v1/workspace/submit', {
            method: 'POST',
            body: JSON.stringify({
              preset: preset.value,
              revision: names.find((item) => item.name === preset.value)?.revision,
              request_id: id,
              ...(!scriptBox.hidden ? { script: script.value } : {}),
              ...(Object.keys(limits).length ? { limits } : {}),
              reason: reason.hidden ? '' : reason.value,
            }),
          });
          if (scope !== getProfile() || !preset.isConnected) return;
          if (requestId === id) {
            reason.value = '';
            script.value = '';
            sensitive.checked = false;
            requestId = null;
          }
          showNotice(
            job.state === 'queued'
              ? '실행 요청을 대기열에 넣었습니다.'
              : '기존 작업 상태를 확인했습니다.',
          );
          await load({ quiet: true });
        }, submit),
      'primary',
    );
    return el(
      'div',
      props,
      el('label', {}, '실행 구성', preset),
      reason,
      allocation,
      budget,
      scriptBox,
      consent,
      submit,
    );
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
      el('div', { id: 'workspace-live' }, workspaceLive(work)),
      work.requires_hub?.length
        ? el(
            'p',
            { class: 'hint' },
            work.requires_hub.join(', ') +
              ' 구성은 인증정보와 연결되어 있습니다. MCP Hub를 함께 설치하면 사용할 수 있습니다.',
          )
        : null,
      scope !== 'global' ? workspaceLaunch(work) : null,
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

  return {
    workspaceRuns,
    workspaceLaunch,
    refreshWorkspaceLive,
    renderProjectContext,
  };
};
