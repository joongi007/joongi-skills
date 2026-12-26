# ADR-0011: 로컬 자격증명과 실행 승인

상태: accepted · 날짜: 2026-11-14

## 맥락

loopback에서도 다른 로컬 프로세스나 브라우저 요청이 MCP에 접근할 수 있다.
upstream에 위임한 OAuth 권한은 도구 설명의 신뢰와 별개로 통제해야 한다.
POSIX 파일 권한만으로는 인증 비밀의 저장 시 암호화가 되지 않았다.

## 결정

관리 API·범위별 HTTP MCP 자격증명을 분리하고 stdio HTTP bridge에도 동일하게 적용한다.
OS DPAPI·Keychain·Secret Service를 사용하고 잠금·부재 시 평문 fallback 없이 실패한다.
에이전트는 외부 도구 호출에 일회 승인을 받는다. 소유자가 같은 조회를 승인하면 같은 연결·계정·프로젝트와 인수에서만 첫 호출을 포함해 최대 20회까지 허용한다. 도구 단위의 과거 허용은 소유자의 직접 호출로 한정한다.
추가 입력과 Task 후속 처리에는 변경된 요청의 승인이 필요하다. 프로그램에 키를 연결하는 승인으로 에이전트에 원문을 공개할 수 없다. 직접 전달은 소유자가 별도 창에서 매번 새 값을 입력하고 해당 수신 연결과 목적을 확인한 경우만 허용한다.
현재 경계는 [호출 승인과 실행 모드](../operations/05-auth-project-skills.md)를 따른다.
알고 있는 비밀이 upstream 응답·오류에 반사되면 결과 전체를 거절한다.

## 대안과 결과

인접 파일의 자체 AES key는 같은 파일 접근자에게 추가 보호가 약하고 암호 구현 부담을 늘린다.
매 요청 OS 인증 팝업은 백그라운드 stdio 사용과 맞지 않는다. 열린 로그인 키링을 사용한다.
Hub 자체와 같은 사용자 악성 프로세스는 별도의 OS 격리 없이는 여전히 신뢰 경계 안에 있다.
업데이트의 same-origin checksum은 독립된 배포 서명이 아니며 검토한 commit 고정은 clone에서 사용한다.

## 검증

`tests/test_security_boundaries.py`, `tests/test_credential_store.py`, `tests/test_auth.py`,
`tests/test_credential_lock.py`와 3개 OS의 native-vault CI를 사용한다.

2026-11-15 공유 승인함 보완: 동일한 프로필의 여러 프로세스가 lease로 창 하나를 공유한다.
승인 대기는 실패가 아니라 명시적 대기 결과이며 Tasks는 입력 대기 후 재개한다.
네이티브 출력 스키마에는 승인 대기 대안을 추가하고 원래 structured 결과의 제약은 유지한다.
