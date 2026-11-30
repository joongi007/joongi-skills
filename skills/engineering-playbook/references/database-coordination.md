# PostgreSQL advisory lock과 작업 조정

여러 프로세스·scheduler가 같은 논리 자원을 먼저 확보해야 하고 PostgreSQL을 이미 공유할 때 읽는다.
Advisory lock은 앱이 정한 키의 협력적 잠금이다. 모든 writer를 자동 제어하는 row lock·제약 조건과 구분한다.
참여자가 같은 DB·같은 키 규약을 따라야 한다. DB가 다르면 같은 숫자 키로 전역 조정된다고 가정하지 않는다.

## 조정 수단 선택

| 목적 | 우선 비교할 수단 | 확인할 점 |
|---|---|---|
| 짧은 작업 등록·논리 자원별 임계 구역 | transaction-level advisory lock + 필요한 UNIQUE | 실제 commit 경계·동시 등록·대기 예산 |
| 살아 있는 scheduler 중 대표 하나 선택 | session-level advisory lock | 전용 연결·연결 상실 감지·옛 leader의 동작 중단 |
| DB 작업 행을 여러 worker가 나눠 claim | 조건부 UPDATE, row lock·`SKIP LOCKED` 등 | 원자적 claim·lease/재전달·중복 처리 |
| 다른 DB·서비스까지 포함한 긴 작업 | lease·fencing·업무 멱등성 등 별도 계약 | 조정자 장애·외부 부작용·복구 |

PostgreSQL을 이미 쓰면 잠금만을 위해 새 Redis 등을 추가하기 전에 advisory lock을 검토한다.
모든 멀티프로세스 작업에 강제하지 않는다. 데이터 행의 보호라면 해당 row lock·제약이 더 직접적일 수 있다.

## 수명·함수·풀 연결

- 짧은 임계 구역은 `pg_try_advisory_xact_lock` 등을 사용해 같은 transaction에서 처리할 수 있다.
  `false`면 작업을 실행하지 않고 건너뛰기·제한된 재시도를 선택한다. transaction 종료 시 해제된다.
- `pg_try_advisory_lock` 등 session lock은 transaction rollback으로 해제되지 않는다.
  획득한 물리 연결을 유지하고 `finally`에서 같은 연결로 unlock한 뒤 풀에 돌려준다.
  transaction pooling처럼 session 유지가 보장되지 않는 경로에는 그대로 적용하지 않는다.
- session lock을 반복 획득하면 대응하는 unlock도 필요하다. 재진입·취소·예외·연결 재사용에서
  잠금이 남거나 다른 요청의 소유권으로 오인되지 않는지 확인한다.
- 스케줄러 leader는 연결을 잃으면 새 작업 발행을 중단하고 재획득 경로를 따른다. 재연결 성공을
  기존 잠금 보유로 간주하지 않는다. 잠금을 잡은 채 연결을 풀에 반환하거나 긴 DB transaction을 방치하지 않는다.
- `try`가 아닌 대기형 획득에는 timeout·잠금 순서·deadlock 처리를 둔다. 키는 namespace·tenant·자원을
  포함한 안정적인 정수 매핑으로 정하고 SQL 파라미터로 전달한다. Python `hash()`처럼 실행마다 달라질 수 있는 값은 피한다.
  충돌·키 범위·다른 작업과의 공유 규약을 정한다. 잠금 키는 인증·인가 수단이 아니다.

## 잠금과 업무의 정확성을 분리하기

잠금은 영속 작업 상태·중복 방지·exactly-once를 대신하지 않는다. 작업 등록은 필요하면
`작업 종류 + 대상 + 예정 시각` 같은 업무 키의 UNIQUE와 원자적 기록을 함께 사용한다.
접수·outbox·재시도·취소는 [내구성 작업 계약](background-jobs.md)을 따른다.

연결 종료·네트워크 단절·DB failover 뒤 잠금 소유권과 실행 중인 외부 작업의 수명은 다를 수 있다.
이전 leader가 계속 낸 쓰기·메일·결제를 잠금이 되돌리지 않는다. 필요한 대상에서 fencing token·
version 검증·멱등 키를 집행하고 중복 leader·worker 종료·재시작·풀 재사용을 검증한다.
잠금 획득 실패·대기 시간·leader 변경·중복 작업·연결 점유를 관측한다.

관련: [DB 무결성·성능](database-design.md), [실행 역할과 작업 복구](background-jobs.md).
확인일: 2026-12-01. PostgreSQL 19 자료이며 사용하는 엔진 버전·드라이버·pool 구성을 대조한다.

- [Advisory lock의 협력적 성격·수명](https://www.postgresql.org/docs/19/explicit-locking.html#ADVISORY-LOCKS)
- [Session/transaction·try/unlock 함수](https://www.postgresql.org/docs/19/functions-admin.html#FUNCTIONS-ADVISORY-LOCKS)
