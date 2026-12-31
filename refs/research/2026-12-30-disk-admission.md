# 개인 PC에서 실행 공간을 예약하고 캐시를 정리하는 기준

2026-12-30에 원문과 공식 문서를 확인해 정리했다. 아래 적용 기준은 이 프로젝트의 설계 판단이다.
운영할 때 필요한 설정과 기본값은 [로컬 실행 관리](../../docs/operations/18-local-workspaces.md#큰-작업을-실행하기-전에-디스크-여유-확인하기)에 둔다.

## 디스크를 CPU처럼 반환할 수 없는 이유

한 작업이 종료되면 스케줄러는 실행 자리를 돌려받는다. 반면 테이블, WAL, 이미지, 빌드 캐시,
영속 볼륨은 그 뒤에도 남을 수 있다. 가상 디스크 안에서 파일을 지운 뒤에도 호스트 파일의 크기가 유지될 수 있다.
그래서 **작업 종료, 논리적인 삭제, 호스트의 여유 공간 증가**를 따로 다룬다.
예정된 삭제량이나 다른 작업이 예약하고 잠시 쓰지 않는 양은 새 작업에 빌려주지 않는다.

| 연구 | 참고한 결과와 적용 범위 |
|---|---|
| [Plan-based Job Scheduling for Supercomputers with Shared Burst Buffers](https://arxiv.org/abs/2109.00082) | 노드와 임시 저장소의 예약을 함께 고려한다. 앞 작업이 기다릴 때 작은 작업을 먼저 보내는 backfilling에도 저장소 제약을 적용했다. 슈퍼컴퓨터에서 얻은 수치가 개인 PC에서도 나올지는 확인이 필요하다. |
| [Leveraging Burst Buffer Coordination to Prevent I/O Interference](https://www.mcs.anl.gov/papers/P5500-1215.pdf) | 공유 저장소에 동시에 쓰는 작업끼리 간섭할 수 있다. 여유 공간과 I/O 부하를 따로 보고, 지연 측정 중에는 캐시 정리를 미룬다. |
| [Cost-Aware WWW Proxy Caching Algorithms](https://www.usenix.org/legacy/publications/library/proceedings/usits97/full_papers/cao/cao.pdf) | GreedyDual-Size는 크기와 다시 얻는 비용을 함께 본다. 재빌드 비용을 모르는 Hub가 큰 항목부터 지우면 다음 빌드 비용이 커질 수 있다. |
| [TinyLFU](https://arxiv.org/abs/1512.00727) | 최근 사용 빈도를 캐시 진입 판단에 활용한다. 자주 쓰는 캐시를 보호할 단서다. 빈도만으로 삭제 권한을 판단할 수 없다. |

현재 Hub는 캐시의 소유 범위와 참조·사용 상태부터 검사하고, 남은 후보를 마지막 사용 시각,
사용 횟수, 크기 순으로 비교한다. 위 논문의 알고리즘을 그대로 구현하지 않았다.
사용자 파일과 DB는 비용을 추정하거나 순위를 매기기 전에 제외한다.
로그와 정리 결과를 포함해 작업 DB에 기록할 여유가 필요하므로, 새 작업 접수 제한에 도달해도 중지·복구는 허용한다.

## 운영체제별로 어디까지 보장할 수 있나

| 환경 | 확인할 경계 |
|---|---|
| WSL 2 | [Microsoft의 디스크 설명](https://learn.microsoft.com/en-us/windows/wsl/disk-space)에서 보듯 게스트가 보는 최대 크기와 호스트가 쓸 수 있는 공간은 다르다. 루트 파일시스템과 Windows 드라이브 중 더 빠듯한 쪽이 실행 가능량을 정한다. Docker가 별도 디스크를 사용하면 그 드라이브도 지정한다. |
| Windows | [동적 VHD 관리](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/compact-vdisk)에 따르면 게스트 파일 삭제만으로 파일이 자동 축소된다고 볼 수 없다. 수동 압축은 분리 또는 읽기 전용 연결 등 전제 조건을 먼저 확인한다. Hub는 종료·분리·압축을 실행하지 않는다. |
| macOS | [APFS 볼륨](https://support.apple.com/guide/disk-utility/add-delete-or-erase-apfs-volumes-dskua9e6a110/mac)은 공간을 공유할 수 있고 예약 크기와 quota를 따로 설정할 수 있다. 다른 볼륨에 같은 여유가 보인다고 합산하지 않는다. |
| Linux | [파일시스템 quota](https://docs.kernel.org/filesystems/quota.html)는 별도 설정이다. 기기와 마운트를 확인하고 계정 또는 프로젝트에 설정된 제한을 검증해야 한다. |
| Docker | [볼륨](https://docs.docker.com/engine/storage/volumes/)은 컨테이너 제거 뒤에도 남을 수 있다. [Docker Desktop](https://docs.docker.com/desktop/settings-and-maintenance/settings/)의 가상 디스크 한도 및 위치와 호스트 여유를 구분한다. |
| 단일 노드 k3s | [Pod의 임시 저장소](https://kubernetes.io/docs/concepts/storage/ephemeral-storage/) 초과 때 퇴거가 발생할 수 있다. PVC 요청과 영속 데이터의 물리적 쓰기 상한을 따로 본다. [노드 압박과 최소 회수량](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/)을 참고해 중단·재개가 반복될 때 추가 여유를 둘 수 있게 했다. |

[WSL 설정](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)의 `defaultVhdSize`는 배포판의
가상 디스크 크기에 관한 옵션이다. 이 값을 기존 VHDX의 사용량을 즉시 줄이는 방법으로 안내하지 않는다.
실험적 `sparseVhd`의 신규 디스크 적용과 기존 디스크의 동작도 구분한다.
VHDX 파일 길이는 희소 파일이 실제로 차지하는 바이트와 다르므로 길이 한도는 보수적인 실행 조건으로만 쓴다.
Windows 여유를 읽을 수 없을 때 게스트 수치로 대신하지 않는다. WSL 전용 한도는 다른 OS에서 무시한다.
로컬 작업 관리자는 Linux와 WSL에서 실행한다. 다른 OS에서 용량을 확인할 수 있어도 관리자가 동작한다는 뜻은 아니다.

## 삭제를 허용할 근거와 한계

[BuildKit 자체 GC](https://docs.docker.com/build/cache/garbage-collection/)와 Hub가 승인받아 정리한 결과는 구분한다.
[Buildx의 사용량 표시 코드](https://github.com/docker/buildx/blob/v0.31.1/commands/diskusage.go)에는
사람이 읽기 편하게 단위를 바꾸는 과정이 있다. 표시 문자열을 그대로 예산 계산에 쓰지 않는다.
전용 빌더의 [사용량 레코드](https://github.com/moby/buildkit/blob/master/client/diskusage.go)와
[정리 필터](https://github.com/moby/buildkit/blob/master/cmd/buildctl/prune.go)를 확인한다.
확인한 항목만 하나씩 요청하고 사용 여부, 식별자와 정책을 다시 검사한다. 소유자가 전용이라고 확인하지 않으면 실행하지 않는다.
빌더 외부에서 동시에 접근하면 마지막 확인과 실행 사이에 상태가 바뀔 수 있다. 함께 쓰는 빌더에는 켜지 않는다.
보존할 용량과 삭제 상한은 선택하는 레코드의 합에 적용한다. 내부 GC, 쓰기 경합, 공유 레이어 때문에
호스트에서 실제로 비워지는 바이트까지 고정할 수 없다.

## 검증할 가설

- 같은 여유를 본 두 요청 중 한 요청만 들어갈 수 있다면 둘째는 기다려야 한다. 늦게 돌아온 측정 결과가 더 최근의 부족 신호를 덮으면 안 된다.
- 게스트에서 10 GiB를 지워도 Windows가 그대로라면 Windows 쪽 가용량은 늘지 않아야 한다. 사용자가 확인할 수 있는 수치와 알 수 없는 수치를 구분한다.
- 기존 천만 행, 새로 적재할 천만 행, 천만 요청을 분리한다. [PostgreSQL 크기 함수](https://www.postgresql.org/docs/current/functions-admin.html#FUNCTIONS-ADMIN-DBSIZE)로 본 테이블·인덱스와 [WAL](https://www.postgresql.org/docs/current/runtime-config-wal.html)·임시 파일·결과 파일의 최고 동시 점유량을 구분한다. 표본 선형 추정은 계획에만 사용한다.
- 이미 사용 중인 장치에서 공간을 고갈시키는 시험은 하지 않는다. 합성 용량으로 먼저 검증하고, 실제 장비에서는 독립된 테스트 저장소와 복구 수단을 확보한 뒤 측정한다.
