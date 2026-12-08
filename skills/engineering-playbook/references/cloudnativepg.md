# CloudNativePG의 HA·접속 보안 (PLAYBOOK §25.5)

CloudNativePG(CNPG)를 도입할 때 가용성, 저장 암호화, 앱의 DB 접속 인증을 각각 설계한다. primary 쓰기 주소는 CNPG의 읽기·쓰기 Service(`-rw`)를 사용하고, 승격 후 드라이버·풀이 새 연결을 만드는지 [DB 복구 기준](database-recovery.md)으로 확인한다. PVC와 WAL 아카이브는 [저장 암호화](data-at-rest.md)를 따른다.

## 비밀번호와 인증서 중 선택하기

| 조건 | 접속 방식 | 검증 |
|---|---|---|
| 드라이버와 운영 도구가 비밀번호 인증을 사용 | TLS로 서버 CA·Service DNS를 검증하고 PostgreSQL의 SCRAM-SHA-256을 사용. 서비스별 DB 자격은 Secret Manager에서 관리 | libpq는 `sslmode=verify-full`과 올바른 CA를 지정한다. 해당 드라이버에서도 같은 서버 검증을 켜고, 비 TLS 접속과 잘못된 호스트·CA를 거절하는지 확인한다. |
| 앱에서 DB 비밀번호를 없애고 인증서 수명주기를 운영할 수 있음 | 직접 접속하는 앱은 신뢰한 client CA가 발급한 서비스별 TLS 클라이언트 인증서와 PostgreSQL `cert` 인증을 사용 | `pg_hba.conf`의 TLS 규칙, 인증서 신원과 DB role 매핑, 유효기간·키 교체를 검증한다. 인증서 개인키도 자격이므로 전용 권한으로 전달한다. |
| 짧은 수명의 DB 계정·비밀번호가 필요 | 지원되는 Vault 등 외부 발급기로 DB 자격을 발급하고 만료에 맞춰 풀을 교체 | CNPG의 role 선언과 외부 발급기가 같은 비밀번호를 덮어쓰지 않도록 소유자를 정한다. 공급자 관리형 DB 인증을 자체 CNPG에서도 쓸 수 있는지는 별도로 확인한다. |

SCRAM은 비밀번호 자체를 보내는 방식과 달리 challenge-response로 신원을 증명한다. 비밀번호 방식에서 앱과 Secret 공급 경로에 사용 가능한 원문 자격이 필요하므로, Kubernetes Secret의 Base64를 암호화로 취급하지 않는다. KMS는 자격의 저장 암호화를 도울 수 있고, 실제 DB 로그인은 선택한 PostgreSQL 인증 방식이 처리한다. [PostgreSQL 비밀번호 인증](https://www.postgresql.org/docs/current/auth-password.html) · [CNPG 클라이언트 TLS와 인증서](https://cloudnative-pg.io/docs/1.29/ssl_connections/) · [Vault 동적 DB 자격](https://developer.hashicorp.com/vault/docs/secrets/databases)

CNPG의 PgBouncer Pooler를 쓰면 앱 → Pooler와 Pooler → PostgreSQL을 각각 검사한다. CNPG 1.29의 기본 Pooler는 앱 접속에 비밀번호 인증을 지원하며, Pooler가 DB의 인증 조회를 수행하는 데 쓰는 인증서와 앱 인증서는 역할이 다르다. 앱의 인증서 인증을 원하면 선택한 버전에서 사용자 정의 Pooler 인증 구성을 검증하거나 DB Service로 직접 접속한다. [CNPG Pooler](https://cloudnative-pg.io/docs/1.29/connection_pooling/) · [CNPG StorageClass 보안](https://cloudnative-pg.io/docs/1.29/security/#storage)

## 운영 확인

- 앱·migration·백업·운영 role을 분리하고, 배포 자동화의 DB 관리자 자격을 앱에 전달하지 않는다. RLS를 쓰면 실제 실행 role과 풀에서 [DB 격리](database-design.md)를 검증한다.
- 비밀번호·인증서·CA를 갱신한 뒤 정상 신규 연결과 만료·잘못된 자격의 거절을 확인한다. 승격과 회전이 겹칠 때 재연결을 시험하고, 폐기 후에도 유지되는 세션을 어떻게 종료할지 정한다.
