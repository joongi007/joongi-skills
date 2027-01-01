# 일회용 DB·API와 통합 테스트 실행하기

테스트마다 새 DB와 API를 쓰려면 세 컨테이너를 실행 구성 하나로 등록하세요. Hub는 세 컨테이너의 자원을 함께 예약하고 작업 한 자리만 사용합니다. DB와 API가 준비되면 테스트를 실행하고, 결과를 확인한 뒤 세 컨테이너를 함께 정리합니다.

개발 중 여러 번 접속할 서비스는 [개발 환경 실행과 정리](18-local-workspaces.md), 다른 프로젝트와 함께 쓸 DB는 [공용 서비스](../../site/docs/modules.md)를 참고하세요.

## 첫 실행 확인하기

**Mac에서는** [Colima로 첫 검사 실행하기](21-colima.md#3-compose로-첫-검사-실행하기)를 먼저 따르세요. 실험 단계이며, 아래 Linux·WSL의 `docker pull` 명령은 선택한 VM을 지정하지 않습니다. Mac용 예제로 `demo` 프로젝트를 준비했다면 [통합 테스트](#db-api-테스트를-한-작업으로-묶기)로 바로 이동하세요.

Linux나 WSL에서 **로컬 실행 관리**를 설치하고 로컬 Docker와 Compose를 준비합니다. 이 예제는 Python 이미지 하나만 사용합니다. 이미지를 미리 받아 두세요. 작업 중에는 이미지를 다운로드하거나 빌드하지 않습니다.

새 폴더에서 다음 명령을 실행합니다. `demo`는 처음 등록하는 프로젝트 이름입니다. `register`는 전역 스킬, MCP 서버나 인증정보를 추가하지 않습니다.

```bash
export PATH="$HOME/.local/bin:$PATH"
docker pull python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
joongi-hub workspace register demo "$PWD"
```

다음 JSON을 `workspace.json`으로 저장합니다. 메모리에서 SQLite로 쿼리 하나를 실행합니다. 결과가 다르면 검사가 실패합니다.

```json
{
  "presets": {
    "smoke": {
      "backend": "compose",
      "kind": "job",
      "seconds": 120,
      "disk_mib": 128,
      "components": {
        "test": {
          "image": "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e",
          "command": [
            "python3",
            "-c",
            "import sqlite3; assert sqlite3.connect(':memory:').execute('select 42').fetchone() == (42,)"
          ],
          "cpu_millicores": 250,
          "memory_mib": 128
        }
      }
    }
  }
}
```

`configure`는 해당 프로젝트의 **실행 구성 목록 전체를 교체**합니다. 사용 중인 프로젝트에는 아래 예제를 그대로 적용하지 마세요. 기존 구성을 유지하면서 추가하려면 웹의 **실행 작업 → 설정과 제안**에서 새 이름을 사용하세요.

```bash
joongi-hub workspace configure demo workspace.json
joongi-hub workspace capacity --project demo
```

WSL 배포판의 Windows 드라이브를 찾지 못했거나 Docker 저장소가 다른 곳에 있다면 **공용 → 실행 작업 → 설정과 제안**에서 실제 드라이브를 지정하세요. Windows 여유를 확인하지 못하면 `windows_capacity_unknown`으로 기다립니다. 처음 설정하는 경우에만 아래 예시처럼 **공용 정책 전체**를 등록할 수 있습니다. `C:`와 `D:`는 예시입니다. 실제 저장 위치에 해당하는 로컬 드라이브만 남기세요.

```bash
printf '%s\n' '{"windows_drives":["C:","D:"]}' > policy.json
joongi-hub workspace policy policy.json
```

자동 시작을 켜지 않았다면 다른 터미널에서 `~/.local/bin/joongi-hub workspace worker`를 실행해 두세요. 처음 등록한 폴더로 돌아와 아래 명령을 실행합니다. `revision`은 조회한 설정이 그대로인지 확인하는 값이고, `request_id`는 같은 요청을 구별하는 값입니다.

```bash
REV=$(joongi-hub workspace capacity --project demo | python3 -c '
import json, sys
print(next(p["revision"] for p in json.load(sys.stdin)["presets"] if p["name"] == "smoke"))')
JOB=$(joongi-hub workspace submit demo smoke --revision "$REV" --request-id smoke-1 |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
joongi-hub workspace status --project demo --id "$JOB"
```

`queued`는 접수됐다는 뜻입니다. 마지막 줄의 `status` 명령으로 다시 확인하세요. `state`가 `succeeded`이고 `cleanup`이 `released`면 실행과 정리가 모두 끝났습니다. 실행 중 중지하려면 `joongi-hub workspace stop "$JOB"`을 사용하세요. 직접 띄운 관리자는 남은 작업이 없을 때 Ctrl+C로 종료할 수 있습니다.

## DB, API, 테스트를 한 작업으로 묶기

저장소를 클론했다면 **저장소 루트**에서 다음 예제 파일을 만들 수 있습니다. 먼저 `verify.json`이 없는지 확인하세요. [예제 코드](../../tests/fixtures/workloads.py)는 SQLite에 저장한 값이 HTTP 응답과 일치하는지 확인합니다. 외부 데이터나 계정은 사용하지 않습니다.

```bash
python3 -B - <<'PY' > verify.json
import json
from tests.fixtures.workloads import workload
from tests.test_workspace_live import PY
verify = workload({"backend": "compose"}, PY, "example")
print(json.dumps({"presets": {"verify": verify}}, indent=2))
PY
```

생성한 `verify.json`을 위의 새 프로젝트 폴더에 복사한 뒤 그 폴더에서 실행합니다. `smoke`를 `verify`로 교체합니다.

```bash
joongi-hub workspace configure demo verify.json
REV=$(joongi-hub workspace capacity --project demo | python3 -c '
import json, sys
print(next(p["revision"] for p in json.load(sys.stdin)["presets"] if p["name"] == "verify"))')
JOB=$(joongi-hub workspace submit demo verify --revision "$REV" --request-id verify-1 |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
joongi-hub workspace status --project demo --id "$JOB"
```

`status`에서 `steps`가 `["db", "api", "test"]`인지 확인하세요. 이 예제에서는 각 컨테이너에 CPU 250밀리코어와 메모리 128MiB를 할당합니다. 작업 전체는 CPU 750밀리코어, 메모리 384MiB, 임시 디스크 384MiB를 예약합니다. 이 예제에서는 컨테이너당 128MiB를 지정했습니다. `disk_mib`를 생략하면 컨테이너당 512MiB입니다. 실제 앱으로 바꿀 때는 다음 규칙을 지키세요.

- `kind`는 `job`입니다. `steps`에 `components`의 이름을 한 번씩, 실행할 순서대로 적습니다. 의존 서비스와 마지막 검사를 합쳐 2~8개입니다.
- 마지막을 제외한 각 단계에 `ready`를 명령 배열로 지정합니다. 해당 컨테이너 안에서 실행되며 요청을 처리할 수 있을 때만 0을 반환해야 합니다. 마지막 단계의 종료 코드가 0이어야 검사가 성공합니다.
- 코드와 의존성은 이미지에 포함하세요. 호스트 공개 포트, 영속 볼륨, 공유 DB 연결, 키 전달, 요청에 첨부하는 스크립트와 GPU는 이 구성에 연결할 수 없습니다. 준비 시간도 `seconds`에 포함됩니다.
- Compose에서는 작업 전용 [내부 네트워크](https://docs.docker.com/reference/compose-file/networks/#internal)에서 `db`와 `api`처럼 서비스 이름으로 연결합니다. Hub는 [컨테이너 시작과 서비스 준비](https://docs.docker.com/compose/how-tos/startup-order/)를 구분해 이전 단계의 상태 검사가 성공한 뒤 다음 컨테이너를 시작합니다.
- 단일 노드 k3s에서는 [관리자 정책](19-k3s.md)에 `--steps`가 필요합니다. Kubernetes 1.33 이상에서 이미지 digest를 고정하고, [한 Pod 안의 사이드카](https://kubernetes.io/docs/concepts/workloads/pods/sidecar-containers/)와 마지막 검사 컨테이너가 `127.0.0.1`의 서로 다른 포트로 통신하도록 앱을 설정합니다. 예제에서 `backend`만 바꾸면 주소와 클러스터 설정이 맞지 않습니다.

## 에이전트가 요청하고 결과를 확인하는 순서

1. 현재 폴더에 연결된 프로젝트에서 `hub_workspace_capacity`로 실행 구성, 자원 합계, 대기 중인 작업과 `revision`을 확인합니다. 접속한 프로젝트에 해당 구성이 없으면 소유자에게 등록을 제안합니다.
2. `hub_workspace_submit`에 `preset`, 그 구성의 `revision`, 새 `request_id`를 보냅니다. `steps`에 적힌 서비스는 따로 제출하지 않습니다. `request_id`에는 영문·숫자·마침표·밑줄·하이픈을 1~80자 사용합니다.
3. 접수 응답을 잃었을 때만 같은 인자로 다시 요청합니다. 응답을 받았다면 `hub_workspace_status`에서 작업 ID로 확인합니다. `queued_before`는 같은 프로젝트에서 먼저 대기한 건수입니다. 전체 실행 순서나 시작 시각은 자원 상황에 따라 달라집니다. `schedule.wait_seconds`는 경과 시간입니다. `schedule.next_check`에서 다음 확인 조건을 읽고, `schedule.forecast`가 있을 때만 [예상 시작 범위](18-local-workspaces.md#대기-정보와-예상-시작-범위)를 전달합니다.
4. `failed_step`과 `note`로 실패한 단계를 확인하고, `cleanup`까지 확인합니다. 아직 준비 중이면 `waiting_step`이 표시될 수 있습니다. 수정 후 새 검사를 요청할 때는 최신 `revision`과 새 `request_id`를 사용합니다.

k3s에서 `waiting_for_scheduler`는 노드 배정을 기다리는 상태입니다. `checking_completion`은 마지막 검사의 종료 결과를 확인하는 중입니다. 같은 Job에서 확인한 검사 결과와 종료 시각은 Pod가 먼저 사라져도 보관합니다. Job의 완료 표시가 늦어 이전 종료 기록을 쓸 때는 삭제 요청 직전 Pod를 한 번 더 확인합니다. Job은 삭제 요청 전후에 조회합니다. 확인한 범위에서 Job이나 Pod가 교체됐거나 Job 실패가 확인되면 이전 기록으로 성공 처리하지 않습니다. 삭제가 접수돼도 정리가 끝날 때까지 자리를 반납하지 않습니다. `job_deadline_exceeded`와 함께 표시되는 단계는 마지막으로 준비를 기다리던 단계입니다. 그 단계가 지연의 원인인지는 Pod 이벤트와 로그를 대조해 확인하세요.

작업 관리자는 정리할 때마다 7일이 지난 완료 기록을 지우고 나머지 중 최근 512건만 남깁니다. 관리자가 꺼져 있으면 다음 정리까지 기록이 더 오래 남을 수 있습니다. 같은 요청 ID는 해당 기록이 남아 있는 동안만 중복 실행을 막습니다. [Kubernetes Job](https://kubernetes.io/docs/concepts/workloads/controllers/job/#handling-pod-and-container-failures)은 Pod를 다시 만들 수 있습니다. 외부 결제처럼 중복 실행의 영향이 큰 일은 서비스에서도 중복을 방지해야 합니다.

| 표시 | 확인할 일 |
| --- | --- |
| `concurrency_limit` | 먼저 시작한 서비스가 자리를 계속 쓰는지 확인합니다. 필요 없는 서비스만 중지합니다. |
| `step_image_unavailable` | 표시된 단계의 이미지와 digest가 k3s 노드에 있는지 확인합니다. |
| `readiness_failed`, `step_start_failed` | 서비스와 준비 확인 명령을 각각 점검합니다. |
| `step_exited`, `step_failed` | 테스트 도중 의존 서비스가 종료됐는지, 마지막 검사에서 오류가 났는지 구분합니다. |
| `cleanup_retry`, `resource_ownership_unconfirmed` | 관리자가 다시 확인하는 동안 예약이 유지됩니다. 소유자가 확인되지 않은 자원을 직접 지우지 마세요. |
| `cleanup: preserved` | 같은 이름으로 교체된 자원을 남겼습니다. 현재 소유자를 확인하세요. |
| `checkout_changed` | 등록한 폴더가 달라졌습니다. 경로와 명령을 검토한 뒤 실행 구성을 다시 저장하세요. |

## 여러 worktree에서 같은 앱을 쓸 때

각 폴더로 이동해 서로 다른 프로젝트 이름으로 등록합니다. 각 프로필에 실행 구성을 등록하고 해당 폴더에서 그 프로필로 연결하세요. 개발 서비스는 공용 설정의 **자동 포트와 로컬 도메인**을 먼저 켜고, 컨테이너가 수신하는 `port`와 `host_port: "auto"`를 지정해 포트를 나눕니다. 일회용 테스트는 호스트 포트가 필요 없습니다. 계속 쓸 데이터와 공유 서비스는 별도로 등록하고 허용할 프로젝트를 지정하세요.

[여러 프로젝트에서 대기·실행·정리를 측정한 결과](../development/02-quality.md#여러-프로젝트의-실행과-정리)
