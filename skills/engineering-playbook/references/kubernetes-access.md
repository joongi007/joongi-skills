# Kubernetes 운영자·CI 인증과 배포 권한 (PLAYBOOK §25.6)

`kubectl`의 접속 정보와 자격은 kubeconfig 및 credential plugin에서 온다. kubeconfig에는 장기 토큰·클라이언트 개인키가 들어갈 수 있고, `exec` 설정은 인증 프로그램을 실행한다. 출처가 확인된 kubeconfig만 사용하고 관리자 kubeconfig를 공유·커밋·아티팩트에 첨부하지 않는다. 운영 API는 가능한 사설 endpoint에 두고 접근 네트워크와 신원을 각각 제한한다.

## 접속 주체별 인증

| 주체 | 우선 고려할 방식 | 권한 범위 |
|---|---|---|
| 사람 | 조직 IdP의 SSO, MFA, 수명이 짧은 토큰을 얻는 공식 credential plugin 또는 검증된 `exec` 플러그인 | 개인 신원과 IdP 그룹을 Kubernetes Role·RoleBinding 또는 공급자 권한 정책에 연결한다. 일상 운영과 긴급 관리자 권한을 분리한다. |
| 외부 CI/CD | CI의 OIDC 토큰을 공급자 또는 신뢰한 브로커에서 단기 배포 자격으로 교환 | 환경·클러스터별 배포 신원, 저장소·브랜치/환경·audience 등 공급자가 지원하는 신뢰 조건, 배포 대상 namespace와 행위 범위를 지정한다. |
| 클러스터 안의 앱·controller | 전용 ServiceAccount와 필요한 경우 audience·수명이 제한된 projected token 또는 관리형 workload identity | 앱마다 별도 신원을 사용하고 API 호출이 필요 없으면 자동 토큰 마운트를 끈다. GitOps controller도 맡은 namespace와 자원 범위를 제한한다. |

자체 운영은 API server가 지원하는 OIDC issuer·audience·신원/그룹 매핑을 구성한다. 관리형 클러스터에서는 해당 공급자의 공식 인증 흐름을 먼저 선택한다. 예를 들어 EKS에서는 AWS IAM Identity Center 로그인으로 단기 IAM 자격을 얻고, access entry의 그룹과 Kubernetes RBAC 또는 범위가 지정된 EKS access policy로 권한을 준다. 두 인가 경로를 함께 쓰면 실제 허용 범위를 대조한다. CI는 사람의 SSO 세션·관리자 kubeconfig를 재사용하지 않는다. [Kubernetes 인증과 exec plugin](https://kubernetes.io/docs/reference/access-authn-authz/authentication/) · [AWS CLI SSO](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html) · [EKS access entries](https://docs.aws.amazon.com/eks/latest/userguide/access-entries.html) · [GitHub Actions OIDC 예시](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)

## 인가·배포·폐기 검증

- 운영·스테이징 권한을 나누고 배포 신원에는 실제 배포·상태 확인에 필요한 동사·자원만 부여한다. Secret 조회(`get/list/watch`), Pod 접속과 workload 생성·수정, ServiceAccount 토큰 생성, RBAC 변경·대리 실행을 따로 검토한다. workload 생성·수정은 같은 namespace의 Secret이나 ServiceAccount에 간접 접근을 열 수 있으므로 필요하면 namespace·배포 전용 ServiceAccount와 admission 정책을 조합한다.
- 현재 context와 대상 namespace를 확인하고 실제 사용자·배포 신원으로 `kubectl auth can-i`를 실행한다. 허용한 배포와 롤백, 다른 환경·namespace나 Secret·관리 기능의 거절을 구분해 검증한다. 배포 도구가 릴리스 상태 저장에 별도 권한을 요구하는 경우도 실제 사용 범위를 확인한다.
- 퇴사·기기 분실·CI 유출을 가정해 IdP 세션, 그룹·RoleBinding·access entry, CI 신뢰 관계를 어디서 폐기하는지 정한다. 이미 발급한 토큰의 만료와 권한 회수에 걸리는 시간을 각각 확인한다. API 감사 로그는 독립된 저장소로 보내고 자격·정책 변경과 예상 밖의 Secret·관리 접근을 감시한다. Secret 요청·응답의 본문은 감사 로그에서 제외한다. [Kubernetes RBAC 권장사항](https://kubernetes.io/docs/concepts/security/rbac-good-practices/) · [Kubernetes 감사](https://kubernetes.io/docs/tasks/debug/debug-cluster/audit/)

## Kubernetes Secret의 저장 암호화

Secret을 API/etcd에 저장한다면 관리형 서비스의 보장 범위 또는 지원되는 KMS v2 설정을 확인한다. 적용 전부터 있던 Secret은 공급자 절차에 따라 재기록·재암호화됐는지 확인하고 키 회전·etcd 백업 복원도 검증한다. 볼륨의 DB 파일은 [별도 저장 암호화](data-at-rest.md)를 적용하고, Secret API의 조회 권한과 Pod가 읽는 평문은 RBAC·실행 경계에서 보호한다. 외부 Secret Manager 연동으로 Kubernetes Secret을 동기화하면 etcd에도 사본이 남는지 확인한다. [Kubernetes Secret](https://kubernetes.io/docs/concepts/configuration/secret/) · [Kubernetes KMS provider](https://kubernetes.io/docs/tasks/administer-cluster/kms-provider/)
