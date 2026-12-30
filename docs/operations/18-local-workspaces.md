# 로컬 개발 환경 실행과 정리

프로젝트에 등록한 개발 서비스와 일회성 테스트를 Hub의 같은 대기열에서 실행합니다.
로컬 실행 관리를 설치하고 실행 구성을 등록한 뒤 사용할 수 있습니다. 작업 관리자 자동 시작은 기본적으로 꺼져 있습니다. Linux·WSL의 Docker Compose 또는 같은 컴퓨터에 준비한 단일 노드 k3s를 사용합니다.
Hub 웹을 켜 두지 않아도 됩니다.

터미널에서 바로 실행해 보려면 [첫 작업과 DB·API 통합 테스트](20-workload-runs.md)를 따르세요. 기존 서비스를 다시 사용할 때는 이 문서의 `kind: service`를 사용합니다.

## 웹에서 설정하거나 에이전트에게 제안받기

[실행 작업과 자원 관리](../../site/docs/workspace.md)에서 화면과 단계별 예시를 확인할 수 있습니다.
**실행 작업 → 설정과 제안**에서 프로젝트 범위는 이름별 실행 구성을 추가·교체하고, 공용 범위는
자원 정책을 변경합니다. 공용 범위에서 작업 접수 시 관리자 자동 시작을 선택하거나 worker를 직접 실행하세요.

`hub_workspace_configure`는 인자 없이 호출하면 현재 범위의 요약을 반환합니다. 프로젝트에서
`change.presets`로 이름별 교체를, 공용에서 `change.policy`로 정책 일부 변경을 제안합니다.
현재 범위에 하나씩만 대기할 수 있습니다. 소유자가 관리 화면에서 내용을 검토하고 승인·거절합니다.
`proposal_id`로 결과를 조회합니다. 제안은 15분 후 또는 설정 변경 시 만료됩니다. 비밀은 입력하지 마세요.
CLI의 configure는 프로젝트 구성 전체를 교체하고 policy는 전체 정책을 교체합니다.

기존 파일은 `joongi-hub workspace preview my-project compose compose.yaml`로 미리 봅니다.
MCP에서는 `hub_workspace_configure`에 `{"import_file":{"format":"helm","path":"charts/values.yaml"}}`을 보냅니다.
`compose`, `kubernetes`, `helm`의 이미지와 지원하는 자원 값만 읽습니다. 명령, 포트, 네트워크와 마운트는 검토 후 직접 보완하세요. 결과를 저장하거나 기존 자원을 인수하지 않습니다. Compose의 `excluded_by_service`에는 읽어 오지 않은 `ports`, `depends_on`, `healthcheck` 등의 필드 이름만 서비스별로 표시합니다. 통합 테스트의 의존 순서와 준비 확인 명령은 직접 설정하세요.

## 준비하기

1. Hub 관리 화면의 **프로젝트 범위**에서 프로젝트를 추가하고 에이전트에 그 프로젝트 범위의 MCP 연결을 등록합니다.
2. 실행할 이미지와 명령을 검토하고 아래와 같은 JSON 파일을 준비합니다. 이미지와 명령은 사용자 설정에 기록되며 에이전트는 구성 이름으로 요청합니다.
3. 터미널에서 등록합니다. 기존 사용자 설정 파일은 그대로 두고 로컬 실행 구성만 Hub 상태에 복사합니다.

```bash
joongi-hub workspace configure my-project /path/to/workspace.json
```

소스 checkout에서 실행하려면 저장소 루트에서 `python3 -m joongi_hub workspace`를 사용하세요.

파일에 이미 준비된 이미지와 실제 서비스 시작 명령을 지정하세요. 다음 예에서는
Docker에 있는 `example-app:dev`를 사용합니다. 표시된 명령과 포트를 프로젝트에 맞게 바꾸세요.

```json
{
  "policy": {
    "auto_worker": true,
    "windows_drives": ["D:"],
    "cpu_millicores": 4000,
    "memory_mib": 4096,
    "disk_mib": 20480
  },
  "presets": {
    "dev": {
      "backend": "compose",
      "kind": "service",
      "seconds": 7200,
      "components": {
        "api": {
          "image": "example-app:dev",
          "command": ["/app/server"],
          "port": 8080,
          "host_port": 18080
        }
      }
    },
    "affected": {
      "backend": "compose",
      "kind": "job",
      "level": "affected",
      "components": {
        "test": {
          "image": "example-app:dev",
          "command": ["/app/test", "affected"]
        }
      }
    }
  }
}
```

`policy`는 해당 Hub를 공유하는 모든 프로젝트에 적용합니다. 두 번째 프로젝트에서 같은 정책을 유지하려면
`policy` 필드를 생략하세요. Windows 드라이브는 VHDX, Docker Desktop 저장소, 작업 산출물이 실제로 놓이는
볼륨에 맞춰 지정합니다. Linux 쪽 런타임 저장소가 Hub 상태 폴더와 다른 파일시스템에 있다면
`storage_paths`에 그 절대 경로도 지정하세요. 정책만 바꿀 때는 전체 정책을 담은 JSON을
`joongi-hub workspace policy /path/to/policy.json`으로 적용합니다.

`auto_worker: true`이면 웹이나 MCP에서 작업을 접수할 때 로컬 작업 관리자도 시작합니다. 할 일이 없으면 자동으로
종료됩니다. 직접 실행하려면 `joongi-hub workspace worker`를 별도 터미널에서 사용하세요.

## 웹에서 시작·중지하기

`joongi-hub open`으로 관리 화면을 열고, 상단에서 프로젝트를 고른 뒤 **실행 작업**으로 이동합니다.
등록한 실행 구성을 선택하면 시작 전에 필요한 자원을 확인할 수 있습니다. 작업을 요청한 뒤에는 같은
화면에서 대기 이유·실행 상태·접속 주소·결과 로그를 확인하고, 필요할 때 작업을 취소하거나 환경을 중지합니다.

상단 범위를 **공용**으로 바꾸면 프로젝트 전체 작업과 남은 공용 자원 예산을 볼 수 있습니다.
**새 작업 일시 중지**는 다음 작업들의 시작을 보류합니다. 실행 중인 환경은 계속 동작하고,
**새 작업 받기**를 누르면 대기열을 다시 처리합니다. 이미지·명령·자원 한도는 **설정과 제안** 또는 CLI에서 등록합니다.

## 에이전트에 요청하기

- “이 프로젝트의 `dev` 환경을 켜고, 접속 주소를 알려줘.”
- “`affected` 테스트를 실행하고 실패가 있으면 알려줘.”
- “`dev`를 중지해 줘. 데이터 볼륨은 보관해.”

등록한 프로젝트의 MCP 연결에서 `hub_workspace_status`, `hub_workspace_submit`, `hub_workspace_stop`을
쓸 수 있습니다. stdio와 HTTP는 같은 실행 상태를 조회합니다. 접수·중지·임대는 stdio 또는 세션을 유지하는 HTTP 연결에서 요청하세요. 세션이 없는 HTTP에서는 이 세 도구가 보이지 않습니다. 최초 등록 후에는 에이전트에서 연결을 다시
열어 도구 목록을 갱신하세요. 각 도구의 실행 범위는 에이전트가 연결한 프로젝트입니다. 구성 이름과 배정량,
작업 ID, 대기 이유는 **실행 작업** 화면에도 표시됩니다. 터미널에서는
`joongi-hub workspace status --project my-project`로 확인할 수 있습니다.

`hub_workspace_capacity`에서 실행 구성, 포트, `active`와 `auto_enable`을 먼저 확인합니다. `agent_sessions`를 켜면 관리자를 자동으로 시작하고 일반 작업도 세션별로 회수합니다. stdio와 자동 등록한 혼합·HTTP 브리지는 30초마다 갱신합니다. 직접 HTTP는 [전용 연결](06-connection-modes.md)에서 요청이나 ping을 보내야 합니다. 마지막 사용자가 연결을 닫거나 갱신 없이 120초가 지나면 관리자가 회수합니다. MCP에서 공유 서비스를 임대하면 `agent_sessions`와 관계없이 세션별로 갱신합니다. 관리 화면에서 임대한 서비스는 프로젝트 단위로 최대 30분간 사용할 수 있습니다. 서비스 종료 시간이 더 빠르면 그때 끝납니다.

개발용 인증정보를 격리 앱에 전달하려면 MCP Hub와 실행 관리가 모두 필요합니다. 키가 연결된 실행, 격리 스크립트와 DB 접속 앱은 에이전트의 연결을 따로 확인합니다. 공용 정책 `auto_modules`로 위임할 수 있는 기능은 등록한 프로젝트의 순수 stdio에서 포트와 실측 기능을 켜는 일입니다. `agent_sessions`와 `auto_modules`는 기본 꺼짐입니다.

### 승인 없이 다음 작업을 진행하는 범위

- 에이전트가 매번 작성하는 검사는 `script_language`가 `python` 또는 `node`인 quick Job을 등록합니다. digest로 고정한 단일 이미지, 최대 600초, UTF-8 32 KiB 이하 스크립트를 지원합니다. 비밀, 소스, 영속 볼륨, 포트, 외부 네트워크를 연결하지 않습니다. Hub는 임시 입력을 한 번 읽거나 요청이 취소되면 정리합니다. `input_cleanup_pending`이면 정리 상태를 확인하세요.
- 키가 필요한 고정 앱은 [인증정보 사용 설정](05-auth-project-skills.md)을 따릅니다. 세션에 남은 승인이 있다면 바로 제출합니다. `credential_scope` 응답이면 반환된 인수 그대로 `hub_environment`에 한 번 요청합니다. 대기하는 동안 독립 검사를 계속합니다.
- 같은 세션에서 `hub_environment`에 `action=status`와 승인 요청 ID인 `request_id`만 보냅니다. 승인된 경우 그 ID를 `permit`으로 보내고, 작업의 `request_id`는 별도로 지정합니다. 거절·만료·결과 미확인일 때 자동으로 재요청하지 않습니다. `user_message`가 있으면 그 문구로 결과를 알리세요. 사용자가 먼저 보낸 승인 ID도 답변과 기록에서 제외합니다.

같은 개발 환경을 다시 요청하면 기존 환경을 재사용합니다. 최상위 `session_cleanup`은 이 연결의 지원 여부입니다. 실제 회수 여부는 개별 작업의 `session_cleanup`을 확인하세요. 관리 화면에서 시작한 환경을 stdio에서 재사용해도 해당 세션 종료 시 중지하지 않습니다. 구성에 `keep_running: true`를 명시한 전용 서비스는 직접 중지합니다. 그 밖에는 `seconds`가 지나면 환경이 자동으로 중지됩니다.
이 시간은 서비스 기본 1시간, 일회성 작업 기본 10분이며 구성에서 바꿀 수 있습니다. 에이전트가 텍스트로
임의 셸 명령이나 Docker 실행 옵션을 제출할 수는 없습니다. 전수 검사 구성에는 `"level": "full"`을 지정하고
실행 요청에 사유를 함께 보냅니다. 사용자가 `pause_new`를 켜면 새 요청은 대기하고 이미 켠 환경은 유지됩니다.

MCP Task로 제출하고 결과를 기다리는 동안 취소하면 그 요청이 새로 확보한 실행 작업이나 세션 사용권을 반납합니다. 다른 사용자가 함께 쓰는 서비스는 유지합니다. 제출이 이미 완료됐다면 반환된 작업 ID로 `hub_workspace_stop`을 호출하세요. 같은 `request_id`는 구성·연결된 인증정보·한도·사유가 그대로일 때만 다시 쓸 수 있습니다.

## 대기열과 동시 실행 한도

프로젝트별 동시 실행 한도와 전체 자원 예산을 함께 적용합니다. 여러 프로젝트가 대기하면 현재 실행
건수가 적은 프로젝트부터 확인합니다. 먼저 접수된 큰 작업이 당장 들어갈 수 없으면 실행 가능한 작업을
뒤에서 찾습니다. 다른 Hub 작업이 같은 호스트 포트를 예약하면 `host_port_reserved`로 대기합니다.
Compose 실행 전 고정 포트가 이미 사용 중이면 `host_port_in_use`로 요청을 종료합니다.
포트를 비우거나 자동 배정으로 바꾼 뒤 다시 제출하세요. 확인 직후 포트가 선점되면 Docker 실행 단계에서 `launch_failed`로 끝날 수 있습니다. 작업 관리자는
자원을 먼저 예약하고 한 차례에 최대 두 작업을 시작합니다. 실행 중인
작업의 상태 확인도 제한된 개수로 병행하므로, 한 런타임이 늦게 응답해도 다른 프로젝트에 남은
예산으로 작업을 시작할 수 있습니다. 같은 디스크에 놓인 프로젝트 볼륨은 예약량을 공유합니다.

기본 동시 실행 한도는 전체 4개, 프로젝트당 2개입니다. 같은 프로젝트에서 서비스가 정상 실행 중이고 일반 자리가 부족하면, 모든 프로젝트를 합쳐 `quick` 검사 한 건에만 추가 자리를 줍니다. 한 컨테이너, GPU 없음, 최대 600초, CPU 1000밀리코어, 메모리와 디스크 각각 1024MiB 이하여야 합니다. CPU·메모리·디스크 예산은 늘지 않습니다.

`quick_slot: false`로 끄면 이미 시작된 검사도 일반 자리로 계산합니다. CLI에서 `parallel` 또는 `per_project`를 지정하고 `quick_slot`을 생략하면 추가 자리가 꺼집니다. DB와 API가 테스트에만 필요하면 [`steps`로 묶어 일반 자리 한 개만 예약](20-workload-runs.md)하세요.

### 대기 정책 선택과 복원

stdio, 세션을 유지하는 HTTP, 로컬 관리 화면과 CLI는 같은 상태 폴더의 대기열을 사용합니다. 정책은 모든 프로젝트에 적용합니다. 에이전트가 공용 범위에서 `hub_workspace_configure`로 아래 변경을 제안하면 소유자가 검토한 뒤 적용합니다. 프로젝트 범위에서 정책을 바꾸거나 요청마다 긴급도를 지정할 수 없습니다.

```json
{"change":{"policy":{"scheduling":"protected","aging_seconds":0,"pressure_guard":true}}}
```

| 설정 | 초기값 | 적용 방식 |
|---|---|---|
| `scheduling` | `fair` | 앞서 설명한 프로젝트별 기본 순서입니다. `protected`는 오래 밀린 작업이 쓸 자리를 남깁니다. |
| `aging_seconds` | `0` | 0이면 900초와 `queue_seconds`의 1/4 중 작은 값입니다. 1~86,400초로 지정해도 대기 기한의 절반까지만 적용합니다. |
| `pressure_guard` | `false` | 메모리·스왑·디스크가 과부하 상태이면 새 실행만 보류합니다. |
| `shadow` | `false` | `observability: true`일 때 실행 순서를 모의로 비교합니다. 실행이나 예약량을 변경하지 않습니다. |

보호 기준 시간을 넘고 뒤에 온 작업이 먼저 예약된 횟수가 3회 이상이면 우선 검토합니다. 한두 번만 밀려도 기준 시간의 두 배와 대기 기한의 80% 중 짧은 시간을 채우면 같은 규칙을 씁니다. 기본 대기 기한 4시간에서는 각각 15분, 30분입니다. 재시도 중인 k3s 작업은 별도 재확인 간격을 따릅니다.

보호할 때 진행 중이던 일회성 작업이 끝난 뒤 필요한 자리가 생기는지 확인합니다. 그 자리를 차지하지 않는 후속 작업은 먼저 실행할 수 있습니다. 상시 서비스·공유 DB의 종료를 가정하거나 사용 중인 자원을 회수하지 않습니다. 고정 포트가 이미 예약됐다면 포트가 빌 때까지 기다리며 다른 작업은 진행합니다. 보호 대상이 쓸 고정 포트와 충돌할 수 있는 후발 자동 포트 배정도 보류합니다. 보호를 받아도 장비의 여유가 부족하거나 대기 기한을 넘기면 실행을 보장할 수 없습니다.

복원하려면 **공용 → 실행 작업 → 설정과 제안 → 대기 정책 기본값 복원 → 설정 저장**을 선택합니다. MCP로는 다음 네 필드만 제안합니다. 다른 자원 한도나 실측 설정, 이미 접수한 작업은 유지됩니다. CLI의 `workspace policy`는 전체 교체이므로 이 부분 변경 예시를 그대로 사용하지 마세요.

```json
{"change":{"policy":{"scheduling":"fair","aging_seconds":0,"pressure_guard":false,"shadow":false}}}
```

### 대기 정보와 예상 시작 범위

`hub_workspace_submit`이 `queued`를 반환하면 접수가 끝난 상태입니다. 다시 제출하지 말고 `hub_workspace_status`에 반환된 `id`만 보내세요. 조회는 즉시 응답하므로 `preset`이나 `wait_seconds`를 넣지 않습니다. 작업을 취소하라는 요청이 있으면 `hub_workspace_stop`에 같은 ID를 보냅니다. 공유 인프라를 `hub_infra_lease`로 빌렸다면 같은 도구의 `action: "release"`로 반납합니다. 다른 세션이 함께 쓰는 서비스는 유지됩니다.

| 확인할 값 | 해석 |
|---|---|
| `note`, `guidance`, `schedule.next_check` | 대기 사유와 대응 방법, 다시 평가할 조건입니다. `waiting_for_protected_job`은 앞 작업을 위한 자리 확보, `awaiting_dispatch`는 실행 조건 확인 후 다음 배정 대기를 뜻합니다. |
| `allocation`, `schedule.available` | 요청량과 직전 측정에서 예약분을 반영한 가용량입니다. 프로젝트 볼륨은 해당 디스크의 여유도 확인합니다. 측정하지 못한 값은 `null`입니다. |
| `schedule.adaptive_allocation` | 실측을 바탕으로 배정량을 조정하는 구성에서 권장량이 있을 때만 표시합니다. 대기 중에는 이 값을 가용량과 비교하세요. 예약이 확정되면 `allocation`이 실제 배정량입니다. |
| `schedule.wait_seconds`, `schedule.overtakes`, `schedule.protected` | 접수 후 지난 시간, 후발 작업이 먼저 예약된 횟수, 현재 자리를 보호하는지 표시합니다. 제출 인자의 `wait_seconds`는 응답을 기다리는 별도 시간입니다. |
| `schedule.forecast` | `earliest_seconds`부터 `latest_seconds`까지 지금부터의 예상 범위와 신뢰도 `confidence`입니다. `shadow_order`, `shadow_next`, `shadow_wait_seconds`는 모의 비교 결과입니다. |
| `schedule.forecast_reason` | 예상 범위가 없을 때 이유를 알려 줍니다. 대기 시간이나 대기 건수만으로 시작 시각을 추정하지 마세요. |

`shadow`는 최근 7일의 종료 기록 최대 512건에서 같은 프로젝트·실행 환경·작업 종류의 성공 기록을 모읍니다. 같은 버전의 기록이 쌓일수록 그 중앙값의 비중이 커집니다. 짧은 성공은 포함하고 실패·취소·메모리 부족은 구분합니다. 같은 버전의 성공이 한 번 이상이고 비교할 실행 시간이 세 건 이상일 때만 범위를 검토합니다. 작업 관리자가 멈췄거나 최근 45초 안에 동작을 확인하지 못하면 예상 범위를 숨깁니다. 최근 실패, 오래된 측정값, 실행 시간의 큰 편차, 미종료 작업 25건 초과, 계산 시간 25ms 초과 등으로 근거가 부족한 경우도 마찬가지입니다. 신뢰도는 기록 수와 변동 폭으로 정한 참고값입니다.

기본 배정 규칙, 접수 순, 짧은 순, 예상 실행 시간과 메모리의 곱이 작은 순, 긴 순을 같은 예산에 대입합니다. 대기 기한 안에 시작할 수 있는 작업이 가장 많은 순서를 고릅니다. 동률이면 예상 대기 시간의 합이 가장 작은 순서를 표시합니다. 기본 규칙으로 예상한 시작 범위와 다른 순서의 예상 대기는 다를 수 있습니다. 이 비교는 기존 `adaptive` 권장량 적용과 별개입니다.

### 자원 여유와 재평가

공용 상한에서 모든 예약을 뺀 값과 장비 가용량에서 사용자 몫과 미사용 예약을 뺀 값 중 작은 쪽만 배정합니다. 시작 중이거나 정리 중인 작업도 실제 반환 전까지 예약을 유지합니다. 실측을 켜고 같은 Linux 호스트의 Compose 컨테이너 ID와 cgroup v2 익명 메모리를 같은 시점에 확인한 경우만 이미 사용한 부분을 중복 차감하지 않습니다. 증거가 없거나 10초를 넘으면 예약 전액을 뺍니다. 이 계산으로 공용 상한을 늘리거나 사용하지 않은 예약을 빌려주지 않습니다.

WSL에서 게스트 측정값을 Windows 가용량에 보태지 않습니다. k3s는 노드와 네임스페이스 한도를 별도로 확인합니다. `pressure_guard`를 켜면 Linux의 메모리·I/O 대기 비율(PSI)과 스왑 입출력, WSL에서 읽을 수 있는 Windows 커밋 사용률·페이지 출력·디스크 대기열을 확인합니다. 예를 들어 메모리 PSI `some avg10`이 20%에 도달하면 보류하고 10% 이하로 내려가면 해당 사유를 해제합니다. 선택 신호가 사라지면 직전 과부하 판단을 최대 45초 유지합니다. 필수 가용량이 없거나 45초를 넘긴 경우에는 새로 측정할 때까지 실행하지 않습니다.

작업 접수·취소·반환 시 실행 중인 로컬 관리자에게 알립니다. 알림이 누락돼도 작업이 있을 때는 한 차례 처리 후 최대 5초를 기다렸다가 다시 확인합니다. 같은 표본을 5초 미만 재사용할 때도 그 사이 확정한 예약을 뺍니다. 보호 중인 작업이 앞 작업의 반환을 기다렸다면 이전 표본만으로 보호를 풀지 않습니다.

공용 상한 자체를 넘긴 제출은 접수되지 않습니다. 오류의 `data.execution`은 `not_started`이며, 지원하는 단일 구성에 한해 `data.suggested_limits`가 포함될 수 있습니다. 조정안은 프로그램이 동작할 최소 요구량을 보장하지 않습니다. 등록한 설정과 최소 요구량을 확인한 뒤 변경하세요.

### 대기 기록 보관

GPU 슬롯이 부족하거나 사용률이 높으면 `gpu_budget`, 사용률을 읽지 못하면 `gpu_capacity_unknown`입니다. 미측정 상태에서는 GPU 작업을 시작하지 않습니다.

실측을 켜면 `hub_workspace_status`의 목록에서 `queue_stats`를, ID로 조회하면 해당 작업의 `timeline`을 확인할 수 있습니다. 접수(`created`), 예약(`reserved`), 실행 준비가 관찰된 시각(`ready`), 종료 또는 정리 시작(`terminal`), 반환(`released`)을 구분합니다. 짧게 끝난 작업은 `ready`를 관측하지 못할 수 있습니다. 첫 실행에 연결된 승인 대기는 `approval_seconds`로 별도 표시합니다. 실행 가능 판정 후 다음 배정까지 관측한 시간은 `dispatch_delay_seconds`입니다.

확인할 수 있는 절전 시간은 종료 기록의 대기·실행 시간에서 제외하되 대기 기한은 그대로 적용합니다. 대기 중 화면에는 접수 후 실제 경과 시간이 표시됩니다. 작업별 사유 변경은 최근 32개만 남깁니다. 새 기록에 명령·인자·환경변수·키를 복사하지 않습니다. 실측을 꺼도 현재 대기의 추월 횟수는 배정·취소까지 관리합니다. 이전 기록에는 기존 보존 기한이 적용됩니다.

프로젝트와 작업 종류별로 배정받은 작업의 평균·P50·P95·최대 대기를 집계합니다. 전체 소요 시간은 최초 접수부터 마지막 반환까지입니다. 추월·만료·확인된 OOM 건수도 확인할 수 있습니다. 종료 코드 137만으로 OOM으로 판정하지 않습니다. `worker_cpu_ms`는 직전 한 차례 처리에서 작업 관리자 프로세스가 소비한 CPU 시간입니다.

순서별 비교 방법과 실기·시뮬레이션 결과는 [대기 정책 검증 기록](../development/03-verification.md#2026-12-30-대기-정책과-실행-순서-비교)에 정리했습니다.

### CPU와 메모리 요청

등록 파일의 각 `components` 항목에 `cpu_millicores`와 `memory_mib`를 지정합니다.
예를 들어 `cpu_millicores: 2000`과 `memory_mib: 4096`은 CPU 두 개 분량과 4GiB입니다.
생략하면 구성요소당 CPU 0.5개 분량과 512MiB를 사용합니다. CPU 값은 실행 시간 한도이며
특정 물리 코어를 지정하지 않습니다. 환경에 API와 DB를 함께 넣으면 각 구성요소의 요구량을 합산합니다.

예산이 다른 `test-light`와 `test-full`을 각각 등록하면 에이전트가 현재 여유에 맞는 구성을 선택할 수
있습니다. `hub_workspace_submit`에는 `preset`, `hub_workspace_capacity`에서 확인한 `revision`과 작업마다 새로 정한 `request_id`를 함께 보내세요. MCP Hub 없이 실행 관리만 설치한 경우와 DB·API 통합 테스트, 스크립트, 키 또는 DB 접속을 사용하는 에이전트 작업은 세 값이 모두 필요합니다. `revision`이 다르면 설정이 바뀐 것으로 보고 거절합니다. 공유 서비스는 `hub_workspace_capacity`의 `shared_services`에서 확인한 `revision`을 `hub_infra_lease`에 전달합니다. 로컬 관리 화면의 `/api/v1/workspace/submit`과 `/api/v1/workspace/lease`에서는 해당 값이 필수입니다. 단일 일반 구성은 `limits`의 `cpu_millicores`와 `memory_mib`로 기존 한도 안에서 배정량을 낮출 수 있습니다. `wait_seconds`는 최대 15초까지 상태를 기다립니다. 한도를 높이려면 설정과 제안에서 수정하거나 등록 파일을 고쳐 다시 등록하세요. 사용 가능한 예산이 부족하면 작업이 대기하고, 실행할 때 Compose 컨테이너에는
CPU·메모리 한도, k3s Pod에는 리소스 요청값과 한도를 적용합니다.
[Docker 컨테이너 자원 제한](https://docs.docker.com/engine/containers/resource_constraints/) ·
[Kubernetes 리소스 관리](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/)

## 실행 대상과 저장 공간

- **Compose**는 로컬 Unix 소켓에서 실행합니다. 사전 빌드한 로컬 이미지를 사용하며, 공개 포트는
  loopback에만 엽니다. 포트와 별도 health check가 없는 성공 상태는 컨테이너 실행 상태를 뜻합니다.
  단일 컨테이너로 실행하는 일회성 작업은 기본으로 네트워크가 꺼집니다. `steps`가 있는 작업은 전용 내부 네트워크만 허용합니다. 외부 연결이 필요한 테스트를 검토한 뒤 구성에
  `"network": "default"`를 넣으세요. 개발 서비스는 Compose 네트워크를 기본 사용합니다.
  `source`로 프로젝트의 소스 하위 폴더를 읽기 전용으로 `/workspace`에 연결할 수 있습니다.
  이미지에는 그 폴더의 파일을 읽을 권한이 있으므로 필요한 파일만 담긴 폴더를 선택하세요.
  `environment`는 비밀이 아닌 설정값에 사용하세요.
- **k3s**는 [준비와 운영](19-k3s.md)에 따라 전용 서비스 계정과 네임스페이스를 먼저 준비합니다.
  각 구성요소에 `requests`와 `limits`를 따로 설정할 수 있습니다. 생략한 요청량은 상한과 같습니다.
  Job 또는 Deployment, ClusterIP 서비스를 만들고 작업 관리자가 루프백 포트 포워딩을 관리합니다.
- **WSL**에서는 Windows 드라이브의 실제 여유도 확인합니다. 저장 공간을 확인할 수 없으면 새 작업을
  대기시킵니다. GPU는 기본 0슬롯입니다. `gpu_slots`를 1로 설정하고 단일 구성요소의 `gpu`를 켜면,
  Windows GPU 카운터의 상태를 확인해 배정합니다. 수치가 없으면 GPU 작업을 대기시키며
  WSL의 GPU 명령이나 NVML을 실행하지 않습니다. Docker GPU 작업은 NVIDIA GPU 사용 환경,
  k3s에서는 NVIDIA device plugin이 필요합니다. Compose는 Docker가 노출하는 GPU를 작업에
  전달하므로 단일 GPU 환경에서 사용하세요. 슬롯은 Hub에서 동시에 실행할 작업 수를 제한합니다.

완료한 작업의 로그 끝부분을 보관하고 작업 리소스를 정리합니다. 파일 산출물 수집은 백로그에 있습니다.
결과는 최대 7일·512건이고,
DB 볼륨과 영속 PVC는 중지·정리 때 보존합니다. 임시 PVC를 해제해도 PV와 원본 파일은 남습니다. 공유 Docker 캐시는 기본 정리 범위에서 제외합니다.
자동 캐시 정리를 원하면 전용 Docker 소켓과 `joongi-`가 앞에 붙은 `docker-container` BuildKit
빌더를 `policy.maintenance.docker_socket`과 `builder`에 지정합니다. `cache_mib`로 캐시 목표량을
정하고, `images_after_days`를 설정하면 Hub에서 사용하지 않는 오래된 dangling 이미지 중
`io.joongi.workspace.prunable=true` 라벨을 붙인 것만 정리합니다. 정리는 작업 관리자 실행 중,
활성 작업이 없는 시간에 수행합니다. k3s 노드 이미지 캐시는 kubelet의 정책을 따릅니다.

디스크 배정은 작업을 받아들일지 판단하는 예산입니다. Compose 영속 볼륨의 실제 쓰기 용량은
저장소 자체의 quota를 적용해야 합니다. VHDX 압축이나 WSL 종료는 별도 유지보수입니다.
수동으로 먼저 실행한 컨테이너의 영향은 호스트 여유에 반영되며 직접 조회하거나 중지하려면
실행에 사용한 도구에서 관리하세요.

## 연결 변경과 정리

- 프로젝트의 경로를 바꾸거나 등록을 해제하기 전에 실행 중인 작업과 상시 서비스를 중지하고 정리가 끝났는지 확인합니다. 대기 작업은 취소됩니다. 이전 경로의 실행 구성 등록, 공유 문서 사본, 반복 승인과 HTTP 연결 권한은 해제합니다. 프로젝트 파일과 보관한 키는 남습니다. 다시 등록하면 비밀 관리와 실행을 다시 설정합니다. 구버전에서 해제한 ID에 실행 중인 작업이 남았다면 **공용 → 실행 작업**에서 이전 환경을 먼저 중지하고 정리가 끝난 뒤 다시 등록하세요.
- 공유 구성이 바뀌면 기존 임대를 회수합니다. 관리 화면의 사용 기한은 해당 화면에서 요청한 임대에만 적용됩니다. 다른 stdio 세션의 임대는 해당 세션에서 반납합니다.
- 상태를 확인할 수 없는 동안에는 주소를 표시하지 않습니다. 사용 기한이 끝나면 상태 조회 결과를 기다리지 않고 정리를 시도합니다. 정리에 실패하면 작업과 예약량을 유지한 채 재시도합니다.
- `kubeconfig_changed`는 전용 kubeconfig가 등록 당시와 달라 작업을 확인하거나 정리할 수 없다는 뜻입니다. 원래 클러스터와 namespace를 확인하세요. 이전 자격이 유효하면 검토한 원래 파일을 복구합니다. 폐기된 자격은 되살리지 말고 관리자가 원래 클러스터 안에서 작업 ID와 레이블을 대조해 정리하세요. 새 클러스터를 향하도록 검사값만 바꾸지 마세요.

## 볼륨 요청과 보관

사용자가 등록할 서비스 구성요소에 `"data": "/data"`를 넣으면 에이전트는 그 구성을 시작할 때
볼륨을 함께 연결합니다. `data`는 컨테이너 안에서 쓸 경로입니다. 에이전트가 호스트 경로를 지정하거나
새 영속 볼륨을 임의로 추가하는 권한은 없습니다. Compose에서는 Hub가 다음 고정 경로를 생성해 연결합니다.

```text
<프로젝트 폴더>/.local/joongi-workspace/volumes/<프로젝트 ID>/<실행 구성>/<구성요소>
```

프로젝트와 같은 파일시스템의 일반 디렉터리를 쓰며 symlink를 통한 이동은 거절합니다. Git 저장소에서는
이 경로가 Git에서 제외돼 있어야 합니다. 새 Compose 서비스는 Hub를 실행한 일반 사용자의 UID/GID로
데이터 폴더에 접근하므로 해당 권한으로 동작하는 이미지를 사용하세요.

k3s는 관리자가 같은 경로에 `Retain` 방식의 로컬 PV를 준비합니다. `claim`과 `pvc_mib`를 지정하고
기존 PVC 연결, 생성 후 유지, 작업 종료 시 해제 중 하나를 선택합니다. [PVC 해제](19-k3s.md)는
디스크의 파일을 지우지 않습니다. Hub와 노드가 같은 로컬 파일시스템을 사용해야 합니다.

관리 화면에서 프로젝트를 선택한 뒤 **실행 작업 → 프로젝트 볼륨**을 열어 보세요. 에이전트는
`hub_workspace_volumes`, 터미널에서는 `joongi-hub workspace volumes --project my-project`로
조회합니다. 현재 Hub 작업이 없는 프로젝트 폴더도 찾으며, 예상 점유량은 한도 내에서 읽습니다.
기존 Docker named volume과 PVC를 사용하던 구성은 저장 방식을 유지하며, 기존 런타임의 용량은
별도로 확인합니다. 기존 데이터를 프로젝트 폴더로 옮기려면 DB별 백업과 복원 절차를 사용하세요.

미연결 볼륨도 이미 쓴 저장 공간을 계속 차지합니다. 프로젝트가 WSL의 Linux 파일시스템에 있으면
프로젝트 로컬 볼륨도 그 VHDX에 들어가고, `/mnt/d`의 프로젝트 볼륨은 Windows의 D 드라이브에
저장됩니다. 환경 중지와 이미지 정리가 볼륨 데이터를 삭제하지는 않습니다.

MCP Hub를 함께 설치하면 개인 위키·인계 메모·워크트리와 프로젝트 볼륨의 크기를 관리 화면의 **프로젝트 자료 → 파일 용량 확인**이나
프로젝트 폴더의 `joongi-hub workflow storage`로 확인할 수 있습니다. 화면에서는 등록한 프로젝트 폴더를
측정하며, 터미널 명령을 Git worktree에서 실행하면 개인 기록은 기본 checkout, 볼륨은 현재 checkout에서
확인합니다. 다른 프로젝트에 제공할 설계 문서는
별도로 검토해 선택합니다. [프로젝트 간 위키 공유](../development/08-workflow-context.md#다른-프로젝트에-설계-근거-공유하기)

[Compose 운영 문서](https://docs.docker.com/reference/cli/docker/compose/up/) ·
[Docker bind mount](https://docs.docker.com/engine/storage/bind-mounts/) ·
[Kubernetes 로컬 볼륨](https://kubernetes.io/docs/concepts/storage/volumes/#local) ·
[WSL 가상 디스크](https://learn.microsoft.com/en-us/windows/wsl/disk-space) ·
[kubeconfig 신뢰 경계](https://kubernetes.io/docs/concepts/configuration/organize-cluster-access-kubeconfig/) ·
[Kubernetes 자원 요청과 제한](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/) ·
[WSL에서 GPU 관측하기](../../skills/engineering-playbook/references/wsl-development.md#wsl에서-gpu-관측하기)

## 선택형 모듈과 운영 경계

[화면과 요청 예시](../../site/docs/modules.md)에서 공용 정책 변경, 포트와 DB 준비 순서를 확인합니다. 정책 키 `observability`, `infrastructure`, `routing`은 모두 기본 false입니다. `hub_module_propose`는 기본적으로 공용 범위의 소유자 검토를 요청합니다. 소유자가 `auto_modules`로 위임한 경우에만 실행 구성이 있는 프로젝트의 순수 stdio 세션에서 `routing`과 `observability`를 바로 켤 수 있습니다.

- Compose의 `host_port: "auto"`는 Docker가 루프백에 동적으로 할당합니다. `hostname: "shop.localhost"`는 표시할 주소입니다.
- 공유 서비스의 `share_with`는 프로젝트 ID 배열입니다. 같은 ID와 경로로 다시 등록해도 이전 권한과 실행 로그를 이어받지 않습니다. 일반 서비스의 계정과 접근 정책은 직접 준비합니다. 두 백엔드 모두 [PostgreSQL 17과 Valkey 8](19-k3s.md)의 프로젝트별 계정, 선택형 RLS 또는 ACL, 앱 연결과 반납을 지원합니다. 제공자와 사용자는 같은 백엔드를 사용합니다. 중지해도 데이터는 남습니다.
- 작업 관리자 실행 중에는 종료 후 7일이 지난 작업과 오래된 기록을 정리합니다. 종료 기록은 최대 512개이며 작업당 최근 720개 측정값을 보관합니다. 작업 관리자가 꺼져 있으면 다음 처리 시 정리합니다.
- 같은 프로젝트 경로와 구성 이름으로 진행 중이거나 최근 7일 안에 종료한 작업을 최대 16개까지 조회하고 설정이 일치하는 실행만 집계합니다. CPU 표본 10개와 전체 표본 12개 미만, 실패·CPU 제한·각 실행에 실제로 배정한 메모리의 90%에 도달했을 때 추천을 보류합니다. CPU는 P95 × 1.25와 관측 최대 중 큰 값을 100m 단위로 올리고 메모리는 관측 최대 × 1.3을 64 MiB 단위로 올립니다. 상한은 사용자가 승인한 값입니다.
- Compose와 k3s 모두 구성요소 한 개, 복제본 한 개에 `adaptive: true`를 지정하면 실행 직전 권장량을 적용합니다. 등록한 상한 안에서 k3s의 명시적인 요청량 이상을 할당합니다. JVM은 힙 이외의 메모리도 사용하므로 고정 힙이나 최소 자원 요구가 있으면 자동 조정을 끄세요.
