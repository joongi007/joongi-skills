# 문서 안내

공통 작업 지침을 설치하고, 여러 MCP 도구를 Hub 하나에서 찾아 사용하는 방법을 안내합니다.
처음이라면 아래 첫 번째 순서로 시작하세요. 이미 설치했다면 필요한 작업으로 바로 이동하면 됩니다.

## 처음 사용하나요?

1. **[무엇을 제공하는지 살펴보기](https://joongi007.github.io/joongi-skills/guide.html)**: 스킬·MCP·Prompts의 역할과 기본 제공 범위를 확인합니다.
2. **[설치하고 첫 연결 확인하기](getting-started/00-index.md)**: 준비 → 설치 → 에이전트에서 스킬 읽기까지 진행합니다.
3. **[외부 MCP 연결하기](getting-started/00-index.md#4-외부-mcp-등록연결로그인하기)**: 필요한 서버를 직접 등록하고 로그인합니다.

처음 설치한 Hub에는 외부 MCP가 등록돼 있지 않습니다. 기본 스킬을 검색해 읽을 수 있다면 연결은 정상입니다.

## 이미 설치했나요?

- **설치를 관리하려면** [업데이트·제거](installation/00-index.md)를 확인하세요. 최초 스크립트도 실행 전에 검증하려면 [보안 설치](installation/04-verified-install.md)를 선택합니다.
- **테스트와 개발 서버를 관리하려면** [Linux·WSL에서 첫 작업 실행](operations/20-workload-runs.md) 또는 [macOS에서 Colima 연결](operations/21-colima.md) 절차를 따르세요. macOS 실행은 실험 단계입니다.
- **도구를 사용하려면** [검색 → 상세 → 호출](operations/08-catalog-search.md)을 따라가세요. [로그인과 호출 승인](operations/05-auth-project-skills.md)은 서로 다른 단계입니다.
- **내 환경에 맞추려면** [관리 화면·연결 방식](operations/06-connection-modes.md), [회사·개인 출처와 검색 설정](operations/14-catalog-preferences.md)을 확인하세요.
- **연결이 안 된다면** [증상별 확인](operations/00-index.md#장애-확인)부터 보세요. 목록이 달라졌다면 [저장 위치 확인과 복구](operations/07-state-consistency.md)가 도움이 됩니다.

## 필요한 기능을 더하고 싶나요?

- [기본 스킬과 MCP 선택지](https://joongi007.github.io/joongi-skills/guide.html#skills): 함께 설치되는 지침과 별도로 준비하는 도구를 구분합니다.
- [브라우저 조작](operations/16-browser-automation.md) · [기존 Windows Edge 연결](operations/17-personal-edge.md)
- [다이어그램·아이콘·3D 제작](operations/13-visual-workflows.md)
- [지원 기능과 호환성](architecture/02-compatibility.md) · [실행·인증의 보안 경계](operations/10-security-boundaries.md)

## 개발하거나 기여하나요?

사용 방법을 익힌 뒤 필요한 자료만 선택해서 읽으세요.

- **제품과 설계**: [목적](01-vision.md) · [범위](02-scope.md) · [구조](architecture/00-index.md) · [설계 결정](adr/00-index.md)
- **구현과 검증**: [개발 절차](development/00-index.md) · [테스트 준비](development/02-quality.md) · [스킬 작성](skill-authoring.md)
- **배포**: [Pages 배포](installation/02-github-pages.md) · [공개 전 점검](installation/03-publication.md)
- **기록과 계획**: [검증 이력](development/03-verification.md) · [보안 검수 기록](operations/09-security-audit.md) · [백로그](development/05-backlog.md)

날짜가 있는 검증 기록은 당시의 결과입니다. 최신 실행 결과는 [GitHub Actions](https://github.com/joongi007/joongi-skills/actions)에서 확인하세요.
문서의 숫자는 읽는 순서이며, 각 폴더의 `00-index.md`에서 하위 자료를 안내합니다.
