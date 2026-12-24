# 설정·비밀 주입과 연결 URL (PLAYBOOK §15)

설정(configuration)과 비밀(secret)을 구분한다. 설정의 기본값·필수값·형식·출처·우선순위·갱신 시점을
정의하고 시작 시 검증한다. 필드명·prefix는 기존 프로젝트 계약을 유지한다.

## 비밀의 저장·주입·수명

- 원문 비밀을 코드·Git·이미지 레이어·빌드 인자·공개 문서에 넣지 않는다.
- 환경변수는 주입 수단 중 하나다. OS credential store·secret manager·KMS·권한 제한 파일/mount 등을
  배포 환경에 맞춰 선택한다. 환경변수도 자식 프로세스·진단·덤프에 노출될 수 있다.
- 로컬 `.env`를 쓰면 Git에서 제외하고 파일 권한·백업·공유 범위를 제한한다. `.env.example`에는
  키와 가짜 값·설명을 둔다. `.env`에만 실제 비밀을 보관해야 한다는 규칙은 없다.
- Vite의 `VITE_*`처럼 브라우저 번들에 포함되는 값에는 비밀을 넣지 않는다.
- 필요한 서비스에 필요한 자격만 주입한다. prefix는 이름 충돌을 줄일 뿐 접근 통제는 아니다.
- 회전 시 reload·재기동·연결 풀 교체와 기존 자격 폐기를 검증한다. 전역 settings나 URL cache를
  무기한 유지하면 새 비밀이 반영되지 않을 수 있다. 복호화 사본 수·수명은 [메모리 지침](memory-secrets.md)을 따른다.
- 오류·로그·repr·설정 출력에 비밀이 포함되지 않게 한다. 마스킹 타입도 사용 순간의 평문을 없애지는 않는다.

### 운영 서비스의 자격 발급과 필요 시 조회

- 서비스·환경·역할별로 자격을 발급한다. 운영 비밀번호가 필요하면 암호학적으로 안전한 난수 생성기(CSPRNG)로 독립적으로 생성해 Secret Manager에 저장한다. DB나 서비스가 지원하면 짧은 수명의 동적 자격 또는 workload identity로 발급하는 토큰을 우선 검토한다. 서명·복호화 전용 장기 키는 가능하면 KMS/HSM에서 연산만 요청한다.
- Secret Manager 조회는 해당 workload identity와 필요한 비밀로 범위를 좁힌다. 사설 endpoint·방화벽·허용 IP/CIDR을 추가해 지정한 workload나 노드에서만 닿도록 한다. NAT로 출발지 주소를 공유하거나 workload가 이동할 수 있으므로 IP 제한과 신원 확인을 함께 사용한다.
- 새 연결을 열거나 자격을 갱신할 때 조회하고, 평문과 복사본의 수명을 필요한 범위로 줄인다. 풀은 연결마다 조회를 반복하지 않도록 만료가 있는 자격을 제한적으로 재사용할 수 있다. 회전 시 새 연결이 새 자격을 사용하고 기존 연결은 계획대로 교체·종료되는지 확인한다. 비밀 저장소 장애 때는 새 연결·갱신 실패를 드러내고, 만료 자격이나 공용 자격으로 넘어가지 않는다.
- 호스트가 장악되면 사용 중인 평문 노출과 허가된 신원으로 비밀이 다시 조회될 위험이 남는다. [메모리 지침](memory-secrets.md)의 노출 범위와 [탐지·대응](incident-response.md#관측과-신호)의 격리·폐기 절차를 함께 적용한다.

[Vault DB 자격 발급](https://developer.hashicorp.com/vault/docs/secrets/databases) · [Secrets Manager 사설 endpoint 예시](https://docs.aws.amazon.com/secretsmanager/latest/userguide/vpc-endpoint-overview.html)

여러 발급처의 자격을 한 번에 교체하거나 폐기할 때는 [키 회전·일괄 폐기 가이드](key-and-credential-rotation.md)의 자격 목록과 복구 순서를 따른다.

## URL 구성요소 인코딩 (§15)

드라이버의 URL builder·명시적 연결 파라미터를 우선한다. SQLAlchemy 예시:

```python
from sqlalchemy import URL

url = URL.create(
    "postgresql+asyncpg",
    username=user,
    password=password,  # 원문 구성요소; 미리 percent-encode하지 않는다
    host=host,
    port=port,
    database=database,
)
engine = create_async_engine(url)
```

문자열 URL이 필요한 경우 userinfo·path·query마다 해당 드라이버의 decoding 규칙에 맞춰 인코딩한다.
`quote_plus`는 form/query의 공백을 `+`로 바꾸므로 모든 드라이버의 password 구성요소에
일괄 적용하지 않는다. percent-encoding이 필요한 userinfo에는 `quote(value, safe="")` 같은 방식을
드라이버 계약과 대조한다. 전체 URL 인코딩·이중 인코딩을 피하고 공백·`+`·`@`·`/`·Unicode를 회귀 검사한다.

## pydantic-settings 선택형 예시

Python에서 `BaseSettings`를 사용할 수 있다. `env_prefix="API_"` 같은 prefix는 팀 명명 규칙이며
모든 프로젝트의 필수값이 아니다. `.env` 보간은 읽는 도구의 지원·우선순위를 검증한다.
`cached_property`는 성능 선택지다. 비밀 포함 URL을 cache하면 재설정·회전·노출·수명 비용을 함께 검토한다.
`Field(description=...)`에는 필드 의미·단위·허용값을 쓰고 실제 자격증명을 넣지 않는다.

관련: [Compose 주입](docker.md), [API key 수명주기](api-key-security.md), [운영 비밀](security-ops.md).
근거(2026-11-27): [SQLAlchemy URL.create·escaping](https://docs.sqlalchemy.org/en/20/core/engines.html).

## 오픈소스 프로젝트의 로컬 실행

- 앱은 환경변수나 파일 경로로 설정을 받게 한다. 저장소에는 값이 없는 `.env.example`과 필요한 변수의 용도를 제공한다. 실제 `.env`는 Git과 이미지 빌드 컨텍스트에서 제외한다. 특정 키 관리 도구가 없어도 기여자가 실행할 수 있게 한다.
- 로컬 Secret Manager는 선택 사항이다. 신뢰한 명령에 필요한 값만 실행 시 전달한다. 환경변수는 자식 프로세스에도 상속된다. 앱이 파일을 요구하면 권한을 제한한 임시 파일을 쓰고 실패·취소 시에도 정리한다. 고정 경로에 평문이 필요하면 소유자가 직접 선택하게 한다.
- 실행 명령이 같아도 의존성이나 프로젝트 코드가 바뀌면 키를 읽는 주체가 달라진다. 외부 PR 검증에는 실제 자격을 주지 않는다. 기존 파일을 옮길 때는 복사한 값과 동작을 검증하고 삭제는 별도로 확인한다.
