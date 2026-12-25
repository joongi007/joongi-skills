---
name: development-workflows
description: 분야별 도구 추천과 설계 근거·세션 인계에 사용한다. 영상 자막·장면 분석은 references/toolkits-media.md를 읽는다. Joongi 개발 가이드, BMAD의 PRD·기획, Superpowers의 TDD·리뷰·병렬 worktree를 비교한다. 프로젝트 위키에서 설계 근거를 찾거나 세션 메모를 이어받을 때 사용한다. 영상·음향·게임·웹·AI·로봇 작업에 필요한 도구 조합과 위임 기준도 찾을 수 있다.
---

# 개발 방식 선택과 작업 재개

| 작업 | 읽을 자료 |
|---|---|
| 기존 코드 수정, 프로젝트 위키 전략·출처·세션 인계·Git worktree·지침 제안 | `references/joongi.md` |
| 요구사항 합의, PRD·UX·아키텍처 | `references/bmad.md` |
| 브레인스토밍, TDD·리뷰, 서브에이전트 | `references/superpowers.md` |
| 직군별 도구 찾기, 작업에 필요한 MCP·CLI·스킬 선택, 도구를 포함한 작업 위임 | `references/toolkits.md` |
| media · 영상 자료 검색·자막·장면 분석·편집·효과음 | `references/toolkits-media.md` |
| 3D 모델링, 2D·3D 게임, UI 개발과 UX 검수 | `references/toolkits-visual.md` |
| 백엔드·AI·데이터·QA·운영·기술 문서 작업 | `references/toolkits-software.md` |
| 로봇 하드웨어·알고리즘, 시뮬레이션과 센서 보정 | `references/toolkits-robotics.md` |

도구를 찾을 때는 사용자가 지정한 도구와 프로젝트 원본·빌드 설정을 먼저 확인한다. 해당 분야의
참조만 읽고, 기존에 쓸 수 있는 도구와 별도 설치·연결이 필요한 후보를 구분한다.

기존 프로젝트 지침과 사용자가 선택한 개발 방식을 우선한다. 여러 방법의 절차를 한 작업에
일괄 적용하지 않는다. 구현 중 기술 판단은 필요한 경우 `engineering-playbook`의 해당 주제를 확인한다.

로컬 Hub CLI가 있는 Git 프로젝트에서는 `joongi-hub workflow list "PRD 기획"`처럼 후보를 찾고,
`joongi-hub workflow status`로 프로젝트의 선택을 확인한다. 사용자가 적용을 요청하면
프로젝트가 `.local/`을 Git 추적에서 제외하는지 확인한다. Joongi 방식을 선택했다면
`joongi-hub workflow select joongi`를 실행한다. BMAD나 Superpowers를 선택했다면 마지막
인수를 `bmad`나 `superpowers`로 바꾼다. 이 명령은 선호하는 방식을 기록한다. 외부 도구가
필요하면 해당 참조의 설치 안내를 따른다. `joongi-hub workflow clear`로 선택을 해제할 수 있다.

현재 세션과 최신 원문에서 필요한 사실과 근거를 확인할 수 있으면 위키 조회를 건너뛴다.
기존 결정의 근거를 찾거나 중단 작업의 맥락을 복구할 필요가 있으면
[Joongi 참조의 선택 기준](references/joongi.md#위키를-쓸지-판단하기)을 따른다.
파일을 직접 읽는 클라이언트는 같은 참조의 프로젝트 경로를 사용할 수 있다.

사용자가 위키나 작업 인계 전략을 물으면 현재 문서와 작업 방식에 맞는 선택지를 먼저 설명한다.
프로젝트 지침에 넣자고 제안할 때는 대상 파일과 추가 문구를 보여 주고 명시적인 승인을 받는다.
사용자가 거부하거나 응답을 보류하면 요청한 작업에서만 이 가이드를 참고한다.
