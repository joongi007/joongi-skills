---
name: engineering-playbook
description: 구현·설계·리뷰·테스트·운영과 보안 검수 가이드다. AI 신뢰성·환각·정보 노출은 references/ai-evaluation.md를 읽는다. 분산 스토리지는 references/distributed-storage.md를 읽는다. docs와 notes의 구분은 references/documentation-testing.md를 읽는다. Rust·Python·Go·Java·C/C++·C#·JS/TS 린트·포맷과 빌드·타입 검사, Codex Security·Claude /security-review, Zero Trust·탐지·복구, API key·JWT/JWKS·BFF/TMB, ReDoS·이미지 압축 폭탄, 문서·테스트 품질, 아키텍처·디자인 패턴·공통 코어·비동기 작업·캐시, DB 설계·RLS·테넌트 격리·EXPLAIN·인덱스·삭제 정책, Redis·Valkey·Kafka ACL, 저장 암호화·TDE·KMS·Secret Manager·키 회전·자격 일괄 폐기·양자내성암호(PQC), CloudNativePG(CNPG)·Kubernetes SSO·kubeconfig·RBAC, Keycloak·OpenFGA, WSL·VHDX 용량 회수, HA·네트워크·DB 복구를 다룬다. FastAPI·SQLAlchemy, React·TypeScript, Java·Actuator, Valkey·Sentinel·PostgreSQL 예시는 해당 스택에서만 적용한다. 기존 프로젝트의 계약을 우선하며 개인 패턴·도구를 강제하지 않는다.
---

# 엔지니어링 가이드

구현·리뷰·설계·테스트·운영 작업에 적용한다. 문장 교정처럼 엔지니어링과 무관한 작업에는 적용하지 않는다.
`PLAYBOOK.md`는 판단 기준과 주제별 읽는 순서다. 전체 본문과 모든 참조를 매번 읽지 않는다.

## 적용 순서

1. [적용 계약](references/application-contract.md)에 따라 목적·수용 조건·범위·기존 결정을 확인한다. 공통 원칙·표준·프로젝트 결정·예시를 구분한다.
2. 아래 표에서 관련 참조만 선택한다. 언어·프레임워크 예시는 그 스택에서만 적용한다.
3. 사용자 지시와 저장소의 구체적인 계약을 우선한다. 예제를 적용하려고 기술을 교체하지 않는다.
4. 변경 위험에 맞는 정상·실패·권한·복구 검사를 하고, 동작이 바뀐 문서를 함께 갱신한다.

## 작업별 참조

| 작업 | 읽을 자료 |
|---|---|
| async·스레드·프로세스, I/O·CPU 작업, 큐·수평 확장 | `references/concurrency.md` |
| AI 학습·병렬 I/O·체크포인트 복구·분산 스토리지·3FS | `references/distributed-storage.md` |
| LLM 신뢰성·에이전트 권한과 도구 선택 평가·NVIDIA garak | `references/ai-evaluation.md` |
| 중복 구현·코어 확장 지점, Hexagonal·Clean Architecture·Modular Monolith, DB 소유권·성능 비교 | `references/architecture.md` |
| 반복 분기·중복 구현에 맞는 Strategy·Adapter·Pipeline·상태 기계, 언어 기능과 현대적인 적용 | `references/design-patterns.md` |
| 선언형 상태 관리, Reconciliation loop·controller·GitOps, IoT Device Twin·대규모 기기 롤아웃·오프라인 복구 | `references/declarative-state.md` |
| 작업 ID 비동기 처리, API·worker·scheduler, 큐 포화·DB 풀·사용자 대기 상태·재시도 | `references/background-jobs.md` |
| Kafka 인입 API·발행 계약, 토픽·consumer group ACL, 파티션 순서·offset·재처리 | `references/kafka-ingress.md` |
| 외부 통신 adapter, 캐시 계층·cache-aside·refresh·bypass·정합성 | `references/external-cache.md` |
| Keycloak·OpenFGA 선택, OIDC·BFF·SSO, 자원 권한·tenant·원장·반영·복구 | `references/identity-authorization.md` |
| 로그인·계정 UI, Keycloak 테마 상속·다국어·배포·회귀 검사 | `references/identity-ui.md` |
| API key 발급·verifier·cache·회전·만료·폐기, 공개 문서·자동화 공격 | `references/api-key-security.md` |
| BFF·Token-Mediating Backend(TMB)·browser-only OAuth, API aggregation | `references/browser-backends.md` |
| JWT·JWK·JWKS, issuer·kid·cache·서명 키 회전·긴급 폐기 | `references/jwt-jwks.md` |
| 공통 기준·지침 충돌·기준 문서·에이전트 판단 기록 | `references/application-contract.md` |
| CS 명칭·약어·의미 구분과 문서 용어 일치 | `references/terminology.md` |
| Spamhaus DROP·IP/CIDR/ASN reputation, IPv6·proxy·피드 갱신·차단·rollback | `references/network-reputation.md` |
| FastAPI 구조, 패키지 이름, router·service·schema, Repository, NATS, constants.py | `references/python-api.md` |
| JWT RS256·jtt·rjti·fjti, 로그인·갱신·로그아웃, 재인증, WebSocket ticket, bcrypt, CORS | `references/auth-jwt.md` |
| React 구조·hooks·Zustand, Axios 401 갱신, WebSocket, 서버 상태와 UI 상태 | `references/frontend.md` |
| Compose 환경변수·볼륨·초기화 컨테이너, build·image, pull_policy, 이미지 버전 | `references/docker.md` |
| structlog, 로그 이벤트·exc_info·민감정보 최소화·MCP stdio 로그 경계 | `references/logging.md` |
| 린트·포맷 공통 기준, 짧은 주석·IDE 함수 설명, 파일·식별자 명명 | `references/lint-naming.md` |
| Rust·Python·Go·Java·C·C++·C#·JS/TS의 포맷 검사, 린트, 빌드·타입 검사 명령 | `references/lint-toolchains.md` |
| asyncio.to_thread, 이벤트 루프·worker 스레드, Task 수명, 타임스탬프 변환 | `references/async-patterns.md` |
| 설정·Secret Manager·필요 시 자격 조회·회전·연결 URL builder | `references/config-secrets.md` |
| 신규 프로젝트 구성·지원 버전·UI–API 경로·실행·중지 계약 | `references/scaffolding.md` |
| 인가·IDOR, 인증, injection·ReDoS, 업로드·이미지 압축 폭탄·디코딩 자원 제한·경로 이탈, SSRF·CORS·CSRF, DoS, 경쟁 상태, XSS | `references/web-security.md` |
| Zero Trust·host 침해·MSA/mTLS, 보안 헤더·CSP·비밀·공급망·백업 | `references/security-ops.md` |
| 기술 도입·배포 전 취약점 확인, 30일 경과 시 전체 스택 재점검·중대 취약점 대응 | `references/vulnerability-management.md` |
| nginx 보안 공지·수정 버전·배포판 backport 확인 | `references/nginx-security.md` |
| 보안 도구 추천·검수 범위 선택, Gitleaks·Semgrep·Trivy·Codex Security·Claude /security-review | `references/agent-security-review.md` |
| 침해 탐지·알림·자동 차단·격리·키 폐기·복구·훈련 | `references/incident-response.md` |
| Java·Spring Boot Actuator, heapdump·관리 endpoint·JMX 노출 | `references/java-actuator.md` |
| 요청 컨텍스트 정리, ThreadLocal·async 전파, 메모리 비밀·core/heap dump | `references/memory-secrets.md` |
| 서비스별 DB·캐시 격리, Redis·Valkey ACL·라이선스, Sentinel quorum·majority·장애 도메인 | `references/infrastructure-ha.md` |
| TCP 연결 장애, Java·JDBC·클라이언트 타임아웃, keepalive·재연결·재시도 | `references/network-failure.md` |
| PostgreSQL 복제·지연·fencing·failover, 백업·RPO·RTO | `references/database-recovery.md` |
| DB·Redis·Valkey·로컬 파일 저장 암호화, TDE·볼륨·필드 암호화·KMS와 키 복구 | `references/data-at-rest.md` |
| KEK·DEK 회전, rewrap·기존 행 재암호화, 인프라 침해 후 자격 일괄 폐기·재발급 | `references/key-and-credential-rotation.md` |
| 양자내성암호(PQC), ML-KEM·ML-DSA·SLH-DSA, 하이브리드 TLS·암호 민첩성 | `references/post-quantum-cryptography.md` |
| CloudNativePG(CNPG) HA, TLS·SCRAM·클라이언트 인증서, PgBouncer·자격 회전 | `references/cloudnativepg.md` |
| DB 설계·RLS·멀티테넌시 격리, PK·인덱스·EXPLAIN·읽기/쓰기 측정, 정규화·FK·ON DELETE | `references/database-design.md` |
| PostgreSQL advisory lock, 멀티프로세스·scheduler 조정, session/transaction·연결 풀·leader 상실 | `references/database-coordination.md` |
| 로컬 Compose·k3s 선택, 프로젝트 격리·자원·중지, etcd·probe·PDB·Helm | `references/kubernetes-helm.md` |
| Kubernetes 운영자·kubectl SSO, kubeconfig, CI OIDC·ServiceAccount·RBAC, etcd Secret 암호화 | `references/kubernetes-access.md` |
| 문서 정본·ADR 대체, 선택형 세션 인계, 실패·복구 테스트, 뮤테이션·DB 검증, 로컬·CI 검사와 캐시 | `references/documentation-testing.md` |
| 프로젝트 규모, 설계 패턴·adapter·circuit breaker·outbox·코드 그래프 | `references/patterns-scale.md` |
| WSL·Windows 설치 경계, 캐시·VHDX 용량 진단, 필요 시 compact 절차 | `references/wsl-development.md` |
| PR·커밋 전 최종 점검 | `references/checklist.md` |

색상·글꼴·간격·시각적 방향은 `applying-design-systems`를 함께 사용한다.
이 플레이북의 프론트엔드 참조는 컴포넌트 구조·hooks·상태·API 사용 규칙을 다룬다.
인프라·장애 복구·문서·테스트 원칙(§25–§27)은 여러 언어에 적용하되,
Python·React·Java 예시 때문에 다른 프로젝트의 기술 스택을 바꾸지 않는다. 중요한 구조·보안 결정은 ADR 등 기존 결정 기록에 남긴다.

## 공통 기준

- 입력·출력·권한·자원 상한을 명시하고 실패를 조용히 성공으로 처리하지 않는다.
- 언어에 관계없이 같은 업무 규칙이 여러 진입점에 반복되면 공통 코어에서 관리한다. 구체적으로 달라지는 지점이 생겼을 때 설정·함수·인터페이스 중 알맞은 구현으로 확장한다.
- DB 작업은 테넌트/권한 경계·무결성·쿼리 계획·읽기/쓰기·용량·삭제/복구 비용을 검토한다. 테넌트가 행을 공유하고 엔진에서 지원하면 RLS를 기본 적용한다. 키·인덱스·정규화·CASCADE는 워크로드에 맞춰 선택한다.
- 데이터와 코드를 섞지 않는다. 안전한 parser·파라미터 바인딩·경로 및 소유권 검사를 사용한다.
- 예방과 함께 탐지·차단·복구를 설계한다. 알림에는 담당자와 다음 행동이 있어야 한다.
- 보안 검토는 `references/web-security.md`의 우선순위를 따르고 관측·대응은 `references/incident-response.md`를 본다.
- Python의 Repository 패턴·JWT 사용자 정의 claim·React 상태 도구는 선택형 예시다. 기존 계약을 임의 변경하지 않는다.
- 기술 도입·배포 전에는 관련 취약점 공지를 확인한다. 관련 엔지니어링·운영 점검 시 마지막 전체 스택 점검 후 30일 이상 지났거나 기록이 없으면 현재 프로젝트를 재점검한다. 긴급 공지는 기다리지 않는다.
- 보안 검수는 변경 위험에 비례하도록 `references/agent-security-review.md`를 따른다. Codex Security 등 외부 검수를 모든 변경의 필수 gate로 만들지 않는다. 선택 검수의 인증·전송 승인 문제로 허용된 로컬 검증·배포까지 멈추지 않는다.
- 중요한 결정은 이유·대안·검증·한계를 남긴다. 새 공통 원칙은 PLAYBOOK의 주제와 관련 참조를 함께 갱신한다.
- 기술 개념은 통용되는 CS 명칭·영어 원어·약어를 필요한 만큼 병기하고 의미를 구분한다. 설명은 자연스러운 한국어로 쓰며 프로젝트 glossary·식별자는 보존한다.
