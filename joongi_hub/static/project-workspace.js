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
      awaiting_worker: '작업 관리자가 아직 접수하지 않았습니다.',
      paused_by_owner: '사용자가 새 작업 실행을 일시 중지했습니다.',
      windows_capacity_unknown: 'Windows 드라이브 또는 호스트 상태를 확인할 수 없습니다.',
      concurrency_limit: '동시 실행 한도에 도달했습니다.',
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
      cleanup_retry: '정리하지 못한 리소스가 있어 다시 확인합니다.',
      runtime_unavailable: '실행 환경의 상태를 확인할 수 없습니다.',
      lease_expired_or_runtime_missing: '보관 기한이 끝났거나 실행 환경이 사라졌습니다.',
    };
    const available = work.capacity?.available;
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
        (job.endpoints || []).map((endpoint) => el('code', {}, endpoint)),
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
    return [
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
      rows.length ? el('div', {}, rows) : el('p', {}, '표시할 로컬 작업이 없습니다.'),
    ].filter(Boolean);
  }

  function settingsPanel() {
    const scope = getProfile();
    const global = scope === 'global';
    const body = el('div', { class: 'workspace-editor' });
    const panel = el('details', { class: 'task-details' }, el('summary', {}, '설정과 제안'), body);
    const endpoint = '/api/v1/workspace/settings';
    const pretty = (value) => JSON.stringify(value, null, 2);
    let generation = 0;
    async function read() {
      const id = ++generation;
      const { revision, current, pending } = await api(endpoint);
      if (id !== generation || scope !== getProfile()) return;
      const apply = async (decision, change) => {
        if (scope !== getProfile()) return;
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
        showNotice(decision === 'reject' ? '제안을 거절했습니다.' : '설정을 저장했습니다.');
      };
      body.replaceChildren(
        el(
          'p',
          {},
          global
            ? '공용 정책은 모든 프로젝트에 적용됩니다. 자동 실행을 켜면 접수한 작업을 처리할 수 있습니다.'
            : '이 프로젝트에서 사용할 실행 구성을 등록합니다. 같은 이름을 저장하면 해당 구성만 교체됩니다.',
        ),
      );
      if (pending) {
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
        body.append(
          el(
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
          ),
        );
      }
      const field = (label, value, type = 'text') => {
        const input = el('input', { type, 'aria-label': label, value: String(value) });
        grid.append(el('label', {}, label, input));
        return input;
      };
      const grid = el('div', { class: 'workspace-fields' });
      const json = el('textarea', { 'aria-label': '설정 JSON', rows: 12, spellcheck: 'false' });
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
        const auto = el('input', { type: 'checkbox' });
        auto.checked = policy.auto_worker;
        grid.append(el('label', {}, auto, ' 작업 접수 시 관리자 자동 시작'));
        const update = () => {
          for (const [key, input] of inputs) policy[key] = Number(input.value);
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
        function update() {
          const unit = {
            image: image.value.trim(),
            cpu_millicores: Number(cpu.value),
            memory_mib: Number(memory.value),
          };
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
                components: { app: unit },
              },
            },
          });
        }
        grid.addEventListener('input', update);
        choose.addEventListener('change', () => {
          grid.hidden = !!choose.value;
          advanced.open = !!choose.value;
          if (choose.value)
            json.value = pretty({ presets: { [choose.value]: presets[choose.value] } });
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
            ? '고급 설정에서 WSL 드라이브와 디스크 정책을 지정할 수 있습니다.'
            : '간편 입력은 Docker Compose를 사용합니다. 포트·볼륨·k3s는 JSON에서 지정하세요. 비밀번호와 토큰은 입력하지 마세요.',
        ),
        advanced,
        save,
      );
    }
    panel.addEventListener('toggle', () => {
      if (panel.open) run(read);
      else {
        generation++;
        body.replaceChildren();
      }
    });
    return panel;
  }

  function workspaceRuns(work = {}) {
    const scope = getProfile();
    const names = work.presets || [];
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
        ? `${selected.backend} · ${jobResources(selected.resources)}`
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
      'small',
    );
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
          rows.length ? el('ul', {}, rows) : el('p', {}, '아직 프로젝트 볼륨이 없습니다.'),
          result.error ? el('p', {}, '일부 프로젝트 폴더를 읽지 못했습니다.') : null,
        );
        storage.querySelector('.workspace-volumes')?.remove();
        storage.append(volumes);
      });
    });
    return el(
      'section',
      { class: 'section workspace-panel' },
      el('h2', {}, '로컬 개발 환경과 작업'),
      settingsPanel(),
      scope !== 'global' && names.length
        ? el('div', { class: 'form-actions' }, preset, reason, submit)
        : null,
      scope !== 'global' && names.length ? allocation : null,
      !work.enabled
        ? el(
            'p',
            {},
            '등록한 실행 구성이 없습니다. 상단에서 프로젝트를 선택하고 설정과 제안을 여세요.',
          )
        : scope === 'global'
          ? el(
              'p',
              {},
              '실행하려면 상단에서 프로젝트를 선택하세요. 이 범위에서는 공용 예산과 전체 작업을 관리합니다.',
            )
          : null,
      scope !== 'global' ? storage : null,
      el('div', { id: 'workspace-live' }, workspaceLive(work)),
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

  return { workspaceRuns, workspaceLive, renderProjectContext };
};
