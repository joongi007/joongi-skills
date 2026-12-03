# 선언형 상태 관리와 Reconciliation loop (PLAYBOOK §27)

## 계속 유지할 상태인가, 끝내야 할 작업인가

운영자가 목표 상태(desired state)를 저장하면 컨트롤러는 관측 상태(observed state)를 읽고 두 상태의 차이를 줄인다.
이 과정을 반복하는 **Reconciliation loop**는 재시작·수동 변경·연결 단절 후에도 정책을 유지할 때 쓴다.
한 곳에서 끝나는 동기 변경은 기존 트랜잭션으로 시작한다. 한 번 수행하고 결과를 남겨야 하는 요청은
[작업 ID·재시도·복구 계약](background-jobs.md)을 먼저 정한다. 컨트롤러로 개별 작업의 완료 상태를 관리할 수도 있다.

| 실제 사례 | 무엇을 유지하거나 확인하나 |
|---|---|
| Kubernetes Controller | Deployment의 목표 복제본 수와 실제 상태를 계속 비교한다. Kubernetes Job은 정해진 작업 완료 횟수에 도달했는지 확인한다. [Kubernetes Controllers](https://kubernetes.io/docs/concepts/architecture/controller/) · [Kubernetes Jobs](https://kubernetes.io/docs/concepts/workloads/controllers/job/) |
| Argo CD | Git에 선언된 설정과 클러스터 상태의 차이를 확인한다. 자동 복구(self-heal)를 켜면 클러스터에서 직접 바뀐 설정도 다시 맞춘다. 수동 운영 변경을 언제 허용하고 누가 Git에 기록할지 정한다. [Argo CD Auto Sync](https://argo-cd.readthedocs.io/en/stable/user-guide/auto_sync/#automatic-self-healing) |
| AWS IoT Device Shadow·Azure IoT Device Twin | 클라우드의 목표 설정과 기기가 마지막으로 보고한 설정을 따로 저장한다. 기기나 컨트롤러가 상태를 비교하고 장비에 적용한다. 재접속한 기기는 최신 목표와 적용 버전을 확인한다. [AWS Device Shadow](https://docs.aws.amazon.com/iot/latest/developerguide/device-shadow-document.html) · [Azure Device Twin](https://learn.microsoft.com/en-us/azure/iot-hub/iot-hub-devguide-device-twins) |

## 컨트롤러의 계약

- **소유권** — 관리자가 바꿀 목표와 기기가 보고할 상태의 쓰기 권한을 분리한다. 여러 정책이 같은 필드를 바꿀 수 있으면 우선순위·예외 범위·만료·감사 기록을 정의한다.
- **버전과 관측 시점** — 요청한 목표 버전, 실제 적용을 확인한 버전, 마지막 관측 시각을 기록한다. 오래된 보고와 지연된 변경 요청이 최신 값을 덮지 못하게 한다. 기기 ID나 버전이 재사용될 수 있으면 등록 세대(epoch)까지 확인한다.
- **성공 조건** — 설정 저장, 기기 수신, 기기의 실제 적용을 구분한다. 기기가 적용 후 읽어 본 값과 목표 버전을 기준으로 성공을 확인한다. 마지막 관측이 유효 시간을 넘기면 상태를 `unknown` 또는 `stale`로 표시한다. 가용성 신호(heartbeat)는 별도로 기록한다.
- **재시도** — 변경·접속 이벤트가 들어오면 비교하고, 이벤트 유실에 대비해 확인 시점이 지난 대상도 다시 읽는다. 적용은 멱등하게 하고, 응답이 유실되면 실제 상태를 먼저 확인한다. 재시도와 동시 실행에 상한을 두고 backoff와 jitter를 적용한다.

## 대규모 IoT에 적용하기

예를 들어 키오스크 1만 대의 메뉴를 12번 버전으로 바꾼다. 기기별 목표와 마지막 적용 버전을 기록하고, 테스트 그룹에서
정상 작동을 확인한 뒤 지역별로 넓힌다. 그룹별 동시 적용 수와 중단 기준을 정한다. 실패·미응답·관측 만료를 구분하고,
성공률의 분모와 다음 그룹으로 넘어갈 최소 관측 수를 미리 정한다.

오프라인 동안 버전 11과 12가 차례로 등록됐고 장비가 12로 바로 올라갈 수 있으면 최신 목표만 보낸다.
반면 개별 작업 ID로 요청한 진단 수집은 각 요청의 만료·실행 여부·결과를 따로 추적한다. 중간 버전이나 단계가 필요한
펌웨어는 기기 모델별 업그레이드 경로를 확인한다. 이벤트와 텔레메트리가 몰려도 설정 적용과 결과 보고에 필요한 처리량을 확보한다.

## 함께 고려할 패턴

| 패턴 | 어울리는 상황 | 결정할 사항 |
|---|---|---|
| Durable Job | 진단 수집이나 재부팅처럼 기기마다 수행 결과가 필요한 요청 | 작업 ID, 만료, 중복 실행 여부, 응답이 사라졌을 때 처리. [AWS IoT Jobs](https://docs.aws.amazon.com/iot/latest/developerguide/jobs-configurations-details.html) |
| Progressive Delivery | 펌웨어·설정을 소수 기기부터 배포 | 기기 집단 선택, 배포 속도, 관측 기간, 자동 중단 조건, 실제로 되돌릴 수 있는 범위. [Azure Device Update](https://learn.microsoft.com/en-us/azure/iot-hub-device-update/device-update-deployments) |
| Confirmed Commit | 네트워크 변경으로 원격 관리 연결이 끊길 수 있음 | 장비가 변경을 임시 적용하고 정해진 시간 안에 관리 경로의 확인을 받지 못하면 이전 설정으로 되돌린다. 실패한 버전을 컨트롤러가 계속 적용하지 않게 한다. [NETCONF RFC 6241 §8.4](https://datatracker.ietf.org/doc/html/rfc6241#section-8.4) |
| Edge autonomy·Store-and-forward | 클라우드가 끊겨도 장비가 현장에서 계속 동작하고 기록을 보낼 수 있어야 함 | 오프라인 정책의 유효 기간·안전한 동작, 메시지 보관 시간·디스크 한도, 재접속 시 전송 속도. [Azure IoT Edge 오프라인 동작](https://learn.microsoft.com/en-us/azure/iot-edge/offline-capabilities) |
| Local-first·CRDT | 여러 장비에서 오프라인으로 작성한 점검 메모를 나중에 병합 | 필드별 병합 의미와 충돌 표시. 권한이나 장비 안전 설정처럼 승인이 필요한 값은 권한 있는 주체가 결정한다. [Automerge](https://automerge.org/docs/hello/) |
| Event Sourcing | 사건 기록을 원본으로 삼아 과거 상태를 복원하거나 다른 조회 모델을 만들어야 함 | 이벤트 스키마와 재생 비용. 변경 이력 조회가 목적이면 현재 상태와 감사 로그를 저장하는 구성부터 검토한다. [Azure Event Sourcing](https://learn.microsoft.com/en-us/azure/architecture/patterns/event-sourcing) |

## 우선 검증할 실패

- 기기가 오프라인인 동안 목표가 여러 번 바뀌고, 재접속 뒤 이전 버전의 메시지가 늦게 도착한다.
- 적용 직후 상태 보고가 유실되거나 컨트롤러가 재시작한다. 실제 기기에서 부수 효과가 중복 실행됐는지 확인한다.
- 많은 기기가 동시에 재접속하거나 한 모델에서 적용이 계속 실패한다. 재시도 부하와 다음 그룹의 배포 중단을 확인한다.
- 네트워크 변경 이후 확인 응답을 전달할 수 없다. 기기가 자체적으로 복구하고 같은 실패를 반복하지 않는지 확인한다.
