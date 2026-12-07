# Kafka 인입·소비 계약과 ACL (PLAYBOOK §4, §23)

Kafka를 도입할 때 API 접수와 broker 쓰기의 경계를 정한다. 업무 처리 요청은 [백그라운드 작업](background-jobs.md)의 작업 ID·상태·재시도 계약을 따르고, 업무 이벤트는 producer·consumer 간 스키마와 전달 계약을 정한다.

## 인입 인터페이스

- 외부 앱·사용자에게는 HTTP/gRPC 접수 API를 둔다. API가 인증·테넌트 인가·스키마·크기·사용자별 할당량을 검증하고, 정해진 토픽과 파티션 키에만 발행한다. 사용자가 broker 주소, 토픽, 테넌트, 발행 권한을 임의로 지정하지 못하게 한다.
- 신뢰 경계 안에서 직접 발행하는 서비스는 호환성을 확인한 Kafka client와 해당 서비스의 인증 자격을 사용한다. 버전이 있는 스키마, 이벤트 ID, producer의 책임, 파티션 키, 보존·재처리 정책을 계약에 둔다. 비밀이나 전체 인증 헤더를 메시지에 저장하지 않는다.
- API 업무 작업은 큐의 내구성 조건을 충족하거나 transactional outbox에 작업과 발행 의도를 함께 기록한 뒤 접수를 확정한다. 접수·발행 확인과 업무 처리 완료는 각각 상태를 관리한다.

## 인증과 ACL

broker 연결은 TLS로 암호화하고 클라이언트 신원은 TLS 위의 SASL 또는 mTLS로 확인한다. 서비스·환경·역할별 principal을 사용하고, 설정한 authorizer가 허용되지 않은 요청을 거절하는지 확인한다. KRaft의 Apache Kafka에서는 `StandardAuthorizer` 설정과 ACL 없는 자원에 대한 기본 거부를 검증한다. 관리형 Kafka에서는 동등한 IAM·ACL 기능을 확인한다.

| 역할 | 기본 허용 범위 |
|---|---|
| Producer | 허용한 토픽에 발행. 사용하는 producer 모드에서 요구하는 추가 권한만 부여 |
| Consumer | 허용한 토픽 읽기와 지정한 consumer group 사용 |
| 재처리·운영 | 필요한 재처리·격리 토픽과 작업에 별도 principal 사용 |

토픽·group·transactional ID는 실제 사용하는 자원별로 제한한다. idempotent·transactional producer에는 선택한 버전과 모드에서 필요한 ACL만 추가한다. 공용 관리자 계정·포괄 wildcard·애플리케이션의 불필요한 토픽 생성 권한은 피한다. 별도 토픽·group 접근, 비인가 발행·읽기·관리 명령 거절을 서비스 principal로 확인한다. [Apache Kafka ACL과 API별 권한](https://kafka.apache.org/43/security/authorization-and-acls/)

## 순서, offset, 재처리

- 순서를 보장할 범위를 정하고 같은 업무 키를 같은 파티션으로 라우팅한다. Kafka의 순서는 파티션 단위다. 같은 파티션에서도 worker가 병렬 처리하면 업무 완료 순서가 달라질 수 있고, retry topic으로 옮기면 그 키의 이후 이벤트가 먼저 처리될 수 있다.
- 결과를 내구성 있게 확정한 뒤 offset을 커밋한다. 병렬 소비라면 파티션별로 처리 완료가 연속된 범위의 다음 offset까지만 커밋한다. rebalance·재시작·결과 저장 후 커밋 전에 장애가 나면 다시 전달될 수 있으므로 결과 저장과 외부 부작용에 멱등 키를 적용한다.
- 소비 속도와 미처리 건수에 상한을 둔다. 포화되면 소비를 일시 중단하는 등 클라이언트의 poll·rebalance 계약 안에서 압력을 조절한다. 일시 오류의 재시도 횟수와 만료를 정하고, 격리 토픽으로 보낼 때는 내구성 있는 저장 뒤 offset을 갱신한다. 재처리 권한과 중복 영향도 검증한다.
- 파티션별 consumer lag, 가장 오래된 작업의 나이, 재처리·격리 건수, 업무 완료 지연을 관측한다. 여러 파티션의 lag 합계를 사용자의 대기 순위로 표시하지 않는다. [Apache Kafka Consumer API](https://kafka.apache.org/43/javadoc/org/apache/kafka/clients/consumer/KafkaConsumer.html)
