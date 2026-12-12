# BMAD

요구사항 합의, 제품 범위, UX와 아키텍처를 문서로 검토할 필요가 있을 때 선택한다.
이미 정한 기능은 공식 `bmad-build` 경로를 비교한다. 도입 전 현재 저장소의 문서 위치와
기존 PRD·ADR을 확인하고, 같은 결정을 별도 산출물에 다시 적을 필요가 있는지 판단한다.

`joongi-hub workflow select bmad`는 프로젝트의 선호 방식을 기록한다. BMAD의 모듈과
스킬은 사용하는 에이전트에 맞는 [공식 설정 안내](https://github.com/bmad-code-org/BMAD-METHOD#readme)를 따른다.
설치 후에는 에이전트에서 필요한 BMAD 스킬을 호출한다.
