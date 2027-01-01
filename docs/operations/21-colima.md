# macOS에서 Colima로 작업 실행하기

**Mac에서 컨테이너 작업을 실행하는 기능은 실험 단계입니다.** Hub 작업 관리자가 Mac에서 실행 순서를 정하고 Colima의 Linux 가상 머신(VM)이 컨테이너를 실행합니다. GitHub의 macOS 26 Intel 러너에서 Compose와 단일 노드 k3s로 작업을 실행하고 복구와 정리까지 확인했습니다. Apple Silicon에서는 아직 검증하지 못했습니다. 먼저 중요 데이터와 키가 없는 새 프로젝트로 시험하세요.

저장 공간을 확인하거나 작업에 필요한 용량만 추정하려면 VM을 만들 필요가 없습니다. Colima를 연결하기 전에도 `joongi-hub workspace capacity --storage '{}'`로 [디스크 여유를 확인](18-local-workspaces.md#개인-pc에-남길-공간)할 수 있습니다.

## 1. 준비하기

[로컬 실행 관리](../installation/00-index.md#설치-구성-선택)를 설치한 Mac의 일반 사용자 터미널에서 진행하세요. [Colima와 Docker CLI](https://colima.run/docs/installation/), Lima의 `limactl`, [Compose 플러그인](https://formulae.brew.sh/formula/docker-compose), SSH와 `lsof`가 필요합니다. k3s도 쓸 때는 `kubectl`을 준비합니다. Hub가 만드는 VM은 macOS 13 이상에서 [VZ와 VirtioFS](https://colima.run/docs/configuration/)를 사용합니다.

```bash
export PATH="$HOME/.local/bin:$PATH"
joongi-hub workspace colima --help
colima version
limactl --version
docker --version
docker compose version
command -v ssh lsof
```

- **공유할 폴더를 따로 만드세요.** 그 안에 둔 파일은 VM에서도 접근할 수 있습니다. 홈 전체, SSH 키, `.env`, 에이전트 설정, Hub 상태, Docker·Colima·Lima 설정, kubeconfig를 공유하지 마세요. 프로젝트와 별도 worktree의 실제 경로도 공유 폴더 안에 있어야 합니다.
- **Hub 상태 폴더 하나에 VM 한 대를 연결합니다.** 같은 Hub의 모든 프로젝트에 적용됩니다. 대기·실행·정리 중인 작업과 PVC 관련 작업을 끝내고 전용 빌더 정리와 GPU 예약을 꺼 두세요. 기존 연결이 있다면 [중지와 연결 해제](#6-작업과-vm을-중지하거나-다시-시작하기)를 먼저 확인하세요.

## 2. 새 VM과 기존 VM 중 하나 선택하기

### 처음이라면 전용 VM 만들기

새 폴더 이름으로 아래 명령을 실행하세요. `create`는 VM을 만들고 부팅합니다. 처음에는 이미지 다운로드와 설치에 시간이 걸립니다. Mac에서 `--kubernetes`로 새 VM을 만들 때는 `colima start`가 끝날 때까지 최대 20분 기다립니다. Docker만 사용하거나 기존 전용 VM을 다시 시작할 때는 최대 8분입니다. 부팅 뒤에는 공유 폴더를 확인합니다. 새 k3s 클러스터에서는 [API 서버의 준비 상태](https://kubernetes.io/docs/reference/using-api/health-checks/)와 시스템 Pod의 소유 관계를 확인합니다. 아직 응답하지 않으면 Mac에서 최대 3분 동안 다시 조회합니다. 다른 네임스페이스의 Pod나 예상과 다른 소유자가 보이면 연결을 중단합니다. 시간이 초과되면 생성을 반복하지 말고 `joongi-hub workspace colima status`에서 `incomplete_setup`을 확인하세요.

```bash
SHARE="$HOME/hub-projects"
mkdir -m 700 "$SHARE" &&
  joongi-hub workspace colima create --share "$SHARE"
```

k3s도 쓸 계획이면 **처음부터** `joongi-hub workspace colima create --share "$SHARE" --kubernetes`를 사용하세요. Compose와 k3s를 같은 VM에서 함께 쓸 수 있습니다. 기본값은 CPU 2개, 메모리 4 GiB, 디스크 30 GiB입니다. 필요하면 생성 시 `--cpus`, `--memory`, `--disk`로 조정하세요.

[k3s 서버의 최소 사양](https://docs.k3s.io/installation/requirements)은 CPU 2개와 메모리 2 GB입니다. 여기에 작업에 필요한 자원까지 더해 VM 크기를 정하세요. CPU가 4개인 Mac에서 호스트에 여유가 있다면 `--cpus 3`으로 시험해 볼 수 있습니다. Mac 자체가 이미 바쁘다면 VM의 CPU를 늘려도 도움이 되지 않을 수 있습니다.

Hub는 임의의 `jh-` 이름과 전용 홈을 만들고 [Docker·Kubernetes 기본 컨텍스트 전환](https://colima.run/docs/commands/)과 사용자 SSH 설정 갱신을 끕니다. 부팅 전에 Mac의 가용 메모리가 VM에 할당할 양과 보호 여유를 합한 값 이상인지 확인합니다. 디스크에는 보호 여유에 더해 2 GiB가 필요합니다. 기본 설정이라면 메모리 6 GiB와 디스크 12 GiB가 남아 있어야 합니다. 이 검사는 작업 실행에 필요한 공간까지 보장하지 않습니다.

### 이미 실행 중인 전용 VM에 연결하기

`dev`를 [Colima 프로필](https://colima.run/docs/profiles/)의 짧은 이름으로, `SHARE`를 실제 공유 경로로 바꾸세요. Docker 런타임으로 실행 중이고 **같은 경로에 쓰기 가능한 공유 폴더가 하나뿐인** 프로필을 사용합니다. 홈 전체를 공유하는 일반 기본 설정이나 여러 경로를 공유하는 VM은 연결할 수 없습니다.

```bash
SHARE="$HOME/hub-projects"
joongi-hub workspace colima attach dev --share "$SHARE"
```

기존 VM의 k3s도 쓰려면 먼저 k3s가 실행 중인지 확인하고 `attach`에 `--kubernetes`를 붙이세요. `attach`는 기존 VM을 재설정하거나 켜지 않습니다. VM 시작과 중지는 계속 소유자가 맡습니다.

### 연결 확인하기

```bash
joongi-hub workspace colima status
```

`connected`와 `reachable`이 모두 `true`인지 확인하세요. `managed`는 Hub가 만든 VM인지, `kubernetes`는 k3s도 연결했는지 나타냅니다. 연결할 때 Hub는 임시 파일로 공유 경로를 검증하고 Docker 소켓이 VM 안의 엔진과 일치하는지 확인합니다. **소유자용 명령의 출력에는 개인 경로가 있습니다.** 채팅이나 이슈에 그대로 붙이지 마세요.

## 3. Compose로 첫 검사 실행하기

아래는 `demo`라는 새 프로젝트의 예시입니다. `SHARE`를 지정한 터미널에서 이어서 진행하세요. 각 단계가 성공하면 다음 단계로 이동합니다. Hub는 작업 중에 사용자 이미지를 받거나 빌드하지 않습니다. 먼저 [Docker의 `--host`](https://docs.docker.com/reference/cli/docker/)로 선택한 VM에만 이미지를 받습니다. `docker context use`로 기본 대상을 바꾸지 마세요.

```bash
IMAGE=python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e
SOCKET=$(joongi-hub workspace colima status | python3 -c '
import json, sys
vm = json.load(sys.stdin)
if not vm.get("reachable"):
    sys.exit("Colima 연결을 확인하세요.")
print(vm["docker_socket"])') &&
  env -u DOCKER_CONTEXT -u DOCKER_HOST docker --host "unix://$SOCKET" pull "$IMAGE"
```

이미지를 받은 뒤 새 프로젝트를 만듭니다. 이미 쓰는 프로젝트가 있다면 이름을 바꾸세요. CLI의 `configure`는 그 프로젝트의 실행 구성을 모두 교체합니다. `docker_socket`은 생략하면 연결한 VM의 소켓을 사용합니다.

```bash
mkdir "$SHARE/demo" && cd "$SHARE/demo" &&
  joongi-hub workspace register demo "$PWD"
```

등록에 성공하면 그 폴더에서 다음을 실행합니다.

```bash
cat > workspace.json <<EOF
{
  "presets": {
    "smoke": {
      "backend": "compose", "kind": "job", "seconds": 120, "disk_mib": 128,
      "components": {
        "test": {
          "image": "$IMAGE", "command": ["python3", "-c", "assert 2 + 2 == 4"],
          "cpu_millicores": 250, "memory_mib": 128
        }
      }
    }
  }
}
EOF
joongi-hub workspace configure demo workspace.json
joongi-hub workspace capacity --project demo
```

기본 설정에서는 **다른 터미널**에서 `~/.local/bin/joongi-hub workspace worker`를 실행해 두세요. 공용 설정에서 **작업 접수 시 관리자 자동 시작**을 켜 두었다면 생략합니다. 원래 터미널의 `demo` 폴더에서 작업을 제출합니다.

```bash
REV=$(joongi-hub workspace capacity --project demo | python3 -c '
import json, sys
print(next(p["revision"] for p in json.load(sys.stdin)["presets"] if p["name"] == "smoke"))')
JOB=$(joongi-hub workspace submit demo smoke --revision "$REV" --request-id smoke-1 |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["id"])')
joongi-hub workspace status --project demo --id "$JOB"
```

`queued`라면 마지막 줄로 같은 작업을 다시 확인하세요. `state`가 `succeeded`이고 `cleanup`이 `released`여야 검사와 정리가 끝난 것입니다. 응답을 놓쳤을 때만 같은 요청 ID와 인자를 재사용합니다. 새 검사는 새 요청 ID로 제출하세요. 다음 단계는 [DB·API 통합 테스트](20-workload-runs.md#db-api-테스트를-한-작업으로-묶기)입니다.

## 4. k3s를 함께 쓰려면

`--kubernetes`로 연결한 Docker VM이 필요합니다. 유휴 상태에서 Hub가 만든 VM이 멈췄다면 먼저 `joongi-hub workspace colima start`로 켜세요. 전용 VM에서 Colima는 k3s를 시작하지만 프로젝트별 정책과 계정은 관리자가 준비합니다.

**관리자가 클러스터의 준비 상태를 확인합니다.** 전용 VM은 `workspace colima status`의 `admin_config`와 `context`를 각각 `ADMIN`, `CTX`에 지정합니다. 기존 VM은 해당 프로필에 맞는 관리자용 파일과 컨텍스트를 따로 확인하세요. [kubectl 대상 지정](https://kubernetes.io/docs/concepts/configuration/organize-cluster-access-kubeconfig/)을 매번 명시합니다. [k3s 관리자 자격](https://docs.k3s.io/cluster-access)은 클러스터 전체에 접근할 수 있습니다. 에이전트에 넘기거나 프로젝트 실행 구성에 넣지 마세요.

```bash
kubectl --kubeconfig "${ADMIN:?}" --context "${CTX:?}" get --raw /readyz
kubectl --kubeconfig "${ADMIN:?}" --context "${CTX:?}" get nodes
kubectl --kubeconfig "${ADMIN:?}" --context "${CTX:?}" top nodes
```

`ok`, Ready 상태인 노드 한 대와 사용량을 확인하세요. 앞에서 지정한 VM의 Docker 소켓으로 실행 이미지와 네트워크 검사 이미지를 준비합니다. [k3s 등록과 정책 검사](19-k3s.md#2-등록과-네임스페이스-준비)에 따라 프로젝트 등록 식별자에 맞는 네임스페이스, RBAC, 입장 정책, 할당량, 네트워크 격리를 설정하고 실제 차단을 확인합니다.

**실행 구성**에는 프로젝트의 `jh-operator` 전용 kubeconfig만 지정합니다. 공유 폴더 밖에 소유자만 읽을 수 있게 보관하세요. 컨텍스트가 해당 프로젝트의 네임스페이스를 선택해야 합니다. API 서버 주소(`https://127.0.0.1:포트`)와 인라인 CA 인증서는 연결한 VM의 값과 일치해야 합니다. 앱은 `jh-workload`로 실행하며 계정 토큰을 자동 마운트하지 않습니다. [전용 계정 등록과 갱신](19-k3s.md#3-실행-계정과-첫-검사)을 따르세요.

## 사용할 수 없는 기능

Colima에서는 GPU 예약과 전용 빌더 캐시 정리를 지원하지 않습니다. Colima의 Compose는 키를 연결한 앱, 공유 DB 제공·접속 구성과 제출할 때 쓰는 스크립트를 받지 않습니다. 필요한 비밀 파일이나 임시 입력을 넘기기 위해 공유 범위를 넓히지 마세요. 검토한 명령과 코드를 이미지에 넣고, 키 없이 실행할 수 있는 검사부터 사용하세요.

## 5. 작업이 대기하거나 연결이 끊겼을 때

**공용 → 실행 작업**에서 전체 대기열을, 프로젝트 범위에서는 해당 프로젝트의 작업을 봅니다. MCP의 `hub_workspace_capacity`와 `hub_workspace_status`에서도 연결 요약과 작업 상태를 확인할 수 있습니다. VM 생성·연결·해제는 소유자 CLI에서만 합니다. `hub_workspace_configure`로 제안한 실행 구성은 소유자가 웹에서 검토하고 승인해야 합니다.

승인한 구성의 실행과 중지는 프로젝트의 stdio 또는 세션을 유지하는 HTTP 연결에서 요청합니다. 에이전트는 다른 세션이나 소유자가 웹에서 시작한 작업을 임의로 취소할 수 없습니다. 소유자는 웹에서 에이전트가 요청한 작업을 확인하고 중지할 수 있습니다.

### 자원 확인 기준

Compose와 k3s가 같은 예산을 씁니다. 아래 수치는 VM 크기와 별도로 적용합니다.

- **CPU와 메모리**는 Mac과 VM에서 따로 측정합니다. CPU는 유휴 시간 비율을 밀리코어로 바꿉니다. Mac에서 k3s를 연결한 경우 VM의 CPU를 두 번 읽는 사이에 1초를 둡니다. 짧은 부하가 측정값에 미치는 영향을 줄이기 위해서입니다. Docker만 연결한 경우에는 0.2초를 둡니다. Mac 메모리는 `vm_stat`의 free·inactive 페이지, VM은 `MemAvailable`을 MiB로 환산합니다. 공용 한도, Mac의 보호 여유를 뺀 가용량, VM의 가용량을 모두 만족해야 합니다.
- **예약량**은 기존 작업에 우선 배정합니다. 자원 실측을 켰고 같은 실행에서 이미 사용 중인 메모리를 확인한 경우에만 VM에서 중복 차감을 줄입니다. 이 값으로 Mac의 여유나 공용 한도를 늘리지 않습니다.
- **디스크**는 Mac의 Hub·VM 저장 위치와 VM 안의 루트·Docker·선택한 k3s 저장소를 확인합니다. 각 파일시스템에 보호 여유를 남겨야 합니다. 공간이 부족할 때 `colima_host`는 Mac, `colima_vm`은 VM에서 공간을 확보해야 한다는 뜻입니다. 가상 디스크 크기를 늘려도 Mac의 실제 빈 공간은 늘지 않습니다.
- **측정 시작 시각**을 `sampled_at`에 유닉스 시간(초)으로 기록합니다. 측정값이 없거나 15초를 넘겼거나 같은 시각에 값이 다르면 새 작업을 시작하지 않습니다. 절전 복귀 뒤에는 최신 측정과 기존 작업 확인을 기다리세요.

### 다시 시도하기 전에

| 상태나 사유 | 조치 |
|---|---|
| `colima_not_configured`, `colima_share_changed` | 연결 여부와 VM의 실제 공유 목록을 확인하세요. 지정한 경로 하나만 같은 위치에 공유해야 합니다. |
| `cpu_millicores_budget`, `colima_cpu_millicores_budget` | 웹의 대기 사유나 `hub_workspace_capacity`의 `active[].guidance`에서 요청량과 배정 가능한 양을 비교하세요. CPU 1개는 1,000m으로 표시합니다. VM 여유가 0m이면 VM 안의 부하부터 확인하세요. 호스트에서 앱을 종료하거나 보호 여유를 줄여도 VM 한도는 커지지 않습니다. |
| `colima_host_reserve`, `colima_capacity_unknown` | Mac의 여유를 확보하거나 작업 관리자와 VM 연결을 복구하세요. 측정값이 갱신될 때까지 같은 작업 ID를 조회합니다. |
| `colima_unavailable`, `colima_identity_changed` | 원래 프로필, 소켓과 공유 경로를 확인하세요. VM이 꺼졌다면 아래 절차로 같은 VM을 다시 켜세요. 새 VM에 기존 작업을 옮겨 실행하거나 정리하지 마세요. |
| `colima_cluster_unavailable`, `kubeconfig_changed` | [클러스터 상태와 전용 계정 복구 절차](19-k3s.md#5-중단과-복구)를 확인합니다. |
| `colima_port_pending` | Compose가 보고한 포트를 Mac의 `127.0.0.1`에서 해당 VM이 전달하는지 확인하는 중입니다. `lsof` 사용 가능 여부와 충돌을 확인하세요. 주소가 보여도 앱 자체의 준비 상태는 따로 확인합니다. |
| `cleanup_retry`, `resource_ownership_unconfirmed` | 원래 연결과 작업 소유권부터 확인하세요. 정리가 끝날 때까지 예약이 남을 수 있습니다. 일괄 삭제하지 마세요. |

작업 관리자가 중간에 종료됐다면 같은 상태 폴더로 `joongi-hub workspace worker`를 다시 시작하세요. 연결이 끊긴 동안 기존 실행의 주소를 숨기고 예약을 유지할 수 있습니다. 복구 후 원래 작업과 정리 결과를 먼저 확인하세요. VM을 다시 켠다고 중단된 앱이 자동으로 재실행되지는 않습니다.

## 6. 작업과 VM을 중지하거나 다시 시작하기

| 원하는 결과 | 방법 |
|---|---|
| 새 작업만 잠시 보류 | 공용 화면의 **새 작업 일시 중지**를 누르세요. 이미 실행 중인 서비스는 계속 동작합니다. **새 작업 받기**로 재개합니다. |
| 대기 중일 때만 취소 | `joongi-hub workspace stop "$JOB" --if-state queued`를 실행하세요. 이미 시작했다면 계속 실행됩니다. |
| 실행한 작업 하나 중지 | `joongi-hub workspace stop "$JOB"`으로 요청하고 같은 작업의 정리 상태를 확인하세요. |
| 전용 VM만 잠시 중지 | 모든 작업을 정리한 뒤 `joongi-hub workspace colima stop`을 씁니다. 연결은 유지됩니다. |
| 전용 VM 다시 시작 | `joongi-hub workspace colima start`를 씁니다. Hub가 정상 중지한 VM은 새 작업을 처리할 때 작업 관리자가 다시 켤 수 있습니다. |
| VM 연결 해제 | 작업과 예약을 모두 정리한 뒤 `joongi-hub workspace colima detach`를 실행합니다. 연결만 해제하므로 중지도 필요하면 먼저 중지하세요. 다시 연결한 뒤에는 실행 구성을 재검토하고 저장해야 합니다. |

[세션 자동 회수](18-local-workspaces.md#에이전트에-요청하기)를 켜도 다른 세션이 쓰는 서비스나 상시 서비스는 남습니다. 작업 관리자는 마지막 작업을 정리한 뒤 Hub가 직접 켠 전용 VM에 한해 유휴 상태를 확인하고 중지를 시도합니다. 기존 VM, 외부에서 다시 켠 VM, 다른 컨테이너가 사용 중인 VM은 자동으로 끄지 않습니다. `colima_busy`라면 남은 작업과 누가 VM을 켰는지 확인하세요.

잠시 쉬었다가 같은 전용 VM을 쓸 계획이면 연결을 유지하세요. 연결을 해제하면 Hub에서 해당 VM을 다시 시작할 수 없습니다. 해제 전에 `joongi-hub workspace colima status`로 프로필과 저장 위치를 확인해 본인만 볼 수 있는 곳에 기록하세요.

**중지와 연결 해제 후에도** [프로젝트 볼륨](18-local-workspaces.md#볼륨-요청과-보관)과 VM은 남습니다. k3s의 임시 PVC를 해제해도 `Retain` PV와 원본 파일은 남습니다. 보존한 데이터는 따로 백업하세요. Hub를 제거하기 전에도 작업 정리와 VM 상태를 확인합니다. 생성 중 오류가 나면 `workspace colima status`의 `incomplete_setup`을 로컬에서 확인하세요. 실패한 프로필이 남아 있을 수 있으므로 생성 명령을 반복하거나 프로필을 일괄 삭제하지 마세요.

## 검증 범위

| 대상 | Compose | 단일 노드 k3s |
|---|---|---|
| [macOS 26 Intel 러너](https://github.com/joongi007/joongi-skills/actions/runs/53144697611/job/164570112408) | 통과 | 통과 |
| Apple Silicon Mac | 실기기 미검증 | 실기기 미검증 |

Intel Mac에서는 GitHub의 4코어 러너에 VZ와 VirtioFS를 사용하는 3 vCPU·4 GiB VM을 만들어 검증했습니다. Colima 0.10.3, Lima 2.3.2, Docker CLI 29.10.2, Compose 5.8.1, kubectl 1.37.4와 k3s v1.37.4+k3s1을 사용했습니다. [Ubuntu KVM](https://github.com/joongi007/joongi-skills/actions/runs/53136135234/job/164543612787)에서도 같은 시나리오를 검증했습니다. 두 환경 모두 테스트 작업과 전용 VM 정리 후 잔여 자원이 0개였고 기본 Docker·Kubernetes·SSH 설정이 유지됐습니다.

위 링크는 개발 중 각 환경에서 통과한 실행 기록입니다. 최종 검사 결과는 [PR 기록](https://github.com/joongi007/joongi-skills/pull/84/checks)에서 확인할 수 있습니다.

[단위 검사](../../tests/test_workspace_colima.py)는 가상 입력으로 자원 경계, 동시 요청, 취소와 재시작을 확인합니다. [통합 검사](../../.github/workflows/colima.yml)는 Ubuntu의 KVM과 Intel Mac 러너에서 각각 전용 VM을 사용하도록 구성했습니다. [실행 시나리오](../../tests/test_colima_live.py)에는 서로 다른 프로젝트의 포트와 데이터, k3s 권한·네트워크·할당량, 공용 예산, MCP와 웹의 승인·취소가 포함됩니다. 작업 중에는 닫힌 로컬 소켓에 연결해 Docker 응답이 없는 상황을 재현합니다. 실행 중인 VM을 강제 종료하지 않습니다. 유휴 전용 VM은 실제로 중지하고 다음 작업이 들어오면 다시 켜는지 확인합니다.

[통합 검사 스크립트](../../scripts/ci_colima.py)가 남긴 단계별 보고서에서 VM 부팅, 측정, 실행 방식별 결과, 재개, 기본 설정 보존과 정리를 따로 확인합니다. 러너 미배정, 가상화 불가, 선행 단계 실패로 건너뛴 검사는 미검증입니다. 러너를 강제 종료하면 정리나 진단 수집도 끝나지 않을 수 있습니다. 진단에는 단계와 수치, 오류 분류만 남기고 키·토큰·쿠키·개인 경로·기본 컨텍스트 이름·kubeconfig 원문은 공유하지 마세요.

[GitHub의 ARM64 macOS 러너](https://docs.github.com/en/actions/reference/runners/github-hosted-runners#limitations-for-arm64-macos-runners)는 중첩 가상화를 지원하지 않습니다. Apple Silicon은 별도 Mac에서 확인해야 합니다. Linux 검사, Intel에서 실행한 ARM 이미지, 기존 macOS Keychain·디스크 검사로 다른 조합의 지원 여부를 판정하지 않습니다.
