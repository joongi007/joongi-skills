# 개발 방식과 세션 재개

에이전트에서 “Hub에서 프로젝트 위키와 병렬 개발 방법을 찾아 줘”라고 요청하면
`hub_search`로 `development-workflows`를 찾아 세 방식의 가이드를 읽을 수 있다.
클라이언트의 MCP 리소스 기능이나 `hub_read_skill`로 본문과 필요한 참조만 연다.
프로젝트 프로필에서 검색하려면 그 프로필의 공용 스킬에 `development-workflows`를 선택한다.
Hub 카탈로그 검색은 스킬을 찾고, 프로젝트 위키의 페이지는 Git checkout에서 `workflow context`로 찾는다.
터미널 명령은 JSON을 반환한다. `list`는 어디서든 실행할 수 있다. 나머지 아래 예시는 대상 프로젝트의 checkout에서 실행한다.
Joongi Skills의 소스에서 이 저장소를 대상으로 시험할 때는 `python3 -m joongi_hub workflow`를 사용한다.

| 목적 | 명령 |
|---|---|
| 개발 방식 검색 | `joongi-hub workflow list "PRD 기획"` |
| 현재 프로젝트의 선택 저장 | `joongi-hub workflow select joongi` |
| 선택 확인 | `joongi-hub workflow status` |
| 인계와 위키 조회 | `joongi-hub workflow context --task transport --query "STDIO transport"` |
| 새 브랜치와 worktree 만들기 | `joongi-hub workflow worktree transport` |

선택은 기본 checkout의 Git에서 제외된 `.local/joongi-workflow.json`에
저장하며 `joongi-hub workflow clear`로 해제한다. 선택 파일이 없으면 Joongi 가이드를 안내한다.
BMAD·Superpowers 선택 후 외부 스킬을 사용할 때는 원본의 해당 에이전트용 설치 방법을 따른다.

`worktree`는 현재 HEAD를 기준으로 `joongi/<작업-id>` 브랜치와 기본 checkout 아래
`.local/worktrees/<작업-id>/`를 만든다. 변경이 보존된 worktree는 Git 명령으로 제거한다.
선택 기록과 worktree 생성에는 프로젝트의 Git 제외 규칙이 필요하다.

`context`는 기본 checkout에서 지정한 작업의 인계 메모를 읽는다. 위키 검색은 기본 checkout의
`.local/wiki/`와 현재 checkout의 `docs/wiki/`에서 상위 5개 제목·요약·경로를 반환한다.
각 폴더는 최대 128개 항목이며, 검색은 바로 아래의 정상적인 UTF-8 Markdown 파일에 적용한다.
위키 페이지와 인계 메모의 개별 읽기 한도는 8 KiB다. 페이지의 첫 제목 뒤의 `Aliases:`를
검색에 쓰고 `Status: superseded`를 가진 페이지는 제외한다.
한 위치를 읽을 수 없거나 한도를 넘기면 `warnings`에 위치를 표시하고 읽을 수 있는 결과를 반환한다.

프로젝트 지침에서 설계 변경·작업 재개가 필요한 경우에만 위 명령을 안내한다. 인계 메모는
작업의 출발점으로 쓰고, 반환된 위키의 경로를 열어 현재 기준 문서·코드와 출처를 확인한다.
팀은 검토한 위키 페이지를 `docs/wiki/`에 공유할 수 있다. 개인 작업 상태는 `.local/`에 보관한다.

## 위키 조회가 필요한 경우

현재 대화와 최신 코드·테스트·ADR에 근거가 있으면 바로 작업한다. 근거의 위치를 알고 원문을 읽을 여유가
있으면 해당 파일을 확인한다. 세션 압축으로 이전 작업 상태가 빠졌다면 작업 ID로 인계 기록을 먼저 찾고,
설계 이유까지 필요하면 검색어를 추가한다. 모델이 강하거나 reasoning effort가 높으면 직접 읽을 수 있는
범위가 넓어질 수 있다. 위키를 열지 결정할 때에는 필요한 근거를 실제로 확보했는지 확인한다.
연구 결과와 평가 방법은 [위키를 쓸지 판단하기](../../skills/development-workflows/references/joongi.md#위키를-쓸지-판단하기)를 참고한다.

## 다른 프로젝트에 설계 근거 공유하기

같은 Hub에 등록한 두 프로젝트에서 한쪽의 위키 문서가 다른 쪽에도 필요하면, 공유할 문서 하나와 받는
프로젝트를 지정한다. 예를 들어 API 서버의 인증 계약을 웹 프로젝트에서 참고할 수 있다.

관리 화면의 상단 범위를 **공용**으로 두고 **프로젝트 자료**를 연다. 출처·대상 프로젝트와 문서 경로를
정한 뒤 **공유 미리보기 → 이 사본 공유** 순서로 실행한다. 같은 화면에서 공유한 사본을 확인하고 철회할 수
있다. 받는 프로젝트를 선택하면 **다른 프로젝트에서 받은 문서**에서 그 프로젝트의 자료를 열 수 있다.

터미널에서도 같은 파일을 검토하고 공유할 수 있다.

먼저 공유할 사본을 미리 본다.

```bash
joongi-hub context preview api web docs/wiki/auth.md
```

출처와 받을 프로젝트, 본문을 확인하고 공유가 승인되면 아래 명령의 `PREVIEW_ID`와 `SHA256`을 미리보기에서 받은 값으로 바꾼다.

```bash
joongi-hub context publish api web docs/wiki/auth.md --preview-id "PREVIEW_ID" --sha256 "SHA256"
```

공유한 목록은 `joongi-hub context list`로 확인한다.
파일이 달라졌으면 공유 전에 새 내용을 확인한다. Hub는 공유한 시점의 사본을 이 컴퓨터의 상태 저장소에
보관한다. 원본이 바뀌면 다시 검토해 공유한다. 위키 안의 다른 링크까지 자동으로 공유되지는 않는다.

이 자료를 받는 프로젝트의 에이전트는 `hub_context_search`로 관련 요약을 찾고
`hub_context_read`로 필요한 본문을 연다. 결과에는 원본 프로젝트 ID·저장소 상대 경로·문서 해시·
공유 시점이 나온다. 원래 문서에 `Verified-Commit`이 있으면 함께 확인할 수 있다. 사본을 참고할 때는
공유 당시 기록임을 고려하고 현재 프로젝트의 기준 문서와 대조한다.
클라이언트가 이전 도구 목록을 유지하면 대상 프로젝트의 Hub 연결을 다시 연다.
공유·철회는 로컬 관리 화면과 터미널에서 할 수 있다. 에이전트는 연결된 프로젝트에서 받은 문서를 조회한다.

`joongi-hub context revoke <공유-id>`로 다음 조회부터 접근을 막을 수 있다. 에이전트가 이미 읽은
내용은 해당 세션에 남을 수 있다. 공유 범위는 `docs/wiki/` 바로 아래의 선택한 Markdown 문서다.
DB 볼륨, `.local/wiki/`, 세션 메모, 체크포인트, 실행 로그는 다른 프로젝트에 공개하는 대상에서 제외한다.

## 결정과 출처를 함께 기록하기

위키 페이지는 현재 결론과 적용 조건을 앞에 둔다. 해당 동작을 확인한 파일·테스트와 설계 근거
PR을 연결한다. 변경 이유를 다시 묻는 일이 있는 주제는 이전 결정과 이를 대체한 커밋 또는 PR을
짧게 기록한다. 필요하면 열람 권한이 있는 세션의 참조를 덧붙인다.

제목 아래의 `Verified-Commit: <전체 커밋 SHA>`는 선택 필드다. 검색 결과에
`verified_commit`과 현재 HEAD와의 비교 결과가 나온다. `different-head`이면 관련 소스가
달라졌는지 확인하고, `same-head`에서도 작업 트리의 미커밋 변경이나 환경 설정을 확인한다.
요약·출처 없는 페이지도 기존 방식으로 찾을 수 있다.

## 프로젝트 지침에 추가하기

“Hub에서 우리 프로젝트에 맞는 LLM Wiki 전략을 추천해 줘”라고 요청하면 에이전트가
`development-workflows`를 찾아 개인 위키, 팀 위키, 세션 인계 중 어떤 방식이 적합한지 설명한다.
반복해서 적용하고 싶다면 파일과 문구를 먼저 확인한다.

```bash
joongi-hub workflow instructions --target agents
joongi-hub workflow instructions --target claude
```

명령은 대상 파일, 추가 문구와 변경 미리보기를 읽기 전용으로 반환한다. 기존 지침에 해당 문구가
있으면 `unchanged`, 표시만 남았거나 본문이 다르면 `review`, 생성 파일은 `generated`로 알려 준다. 에이전트는 대상과 내용을 보여 준 뒤
사용자가 명시적으로 승인한 변경만 적용한다. 생성된 파일이라면 승인 전에 원본과 생성 결과의 범위를
함께 확인한다. 승인 전에는 현재 작업에서만 추천 전략을 참고할 수 있다.

## 중간 체크포인트와 압축 이후 재개

큰 변경은 발견한 사항을 모두 쌓기보다 검증을 마칠 때나 다음 단계로 넘어가기 전에 체크포인트를 갱신한다.
두 필드는 각각 600자 이내로 쓰며, 프로젝트 지침이나 위키를 바꾸는 작업은 별도로 다룬다.

```bash
joongi-hub workflow checkpoint transport --verified "STDIO 계약 테스트 통과" --next "혼합 모드 확인"
joongi-hub workflow context --task transport --query "STDIO transport"
```

체크포인트는 `.local/checkpoints/<작업-id>.json`에 쓴다. 명령이 기록한 HEAD와 현재 HEAD를
비교할 수 있다. `joongi/<작업-id>` 브랜치에서는 작업 ID를 생략할 수 있다.

압축 뒤 읽기를 자동화하려면 **사용자가 선택한 클라이언트의 SessionStart 훅**에 아래 항목을
추가한다. 자동으로 훅을 설치하는 단계는 없다. 훅은 현재 `joongi/<작업-id>` 브랜치에
진행 중인 체크포인트가 있을 때만 짧은 내용을 돌려준다. 파일을 쓰거나 대화 전문을 읽지 않는다.
체크포인트 작성은 검증이 끝났거나 작업을 넘기는 시점에 `workflow checkpoint`로 한다.

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "resume|compact",
        "hooks": [{ "type": "command", "command": "joongi-hub workflow hook" }]
      }
    ]
  }
}
```

Codex는 기존 `.codex/hooks.json`, Claude Code는 `.claude/settings.json`의 `hooks` 설정에
병합한다. 훅이 실행되는 셸에서 업데이트된 Hub를 찾을 수 있도록 필요하면 검토한 절대 경로를 쓴다.
[Codex 훅](https://learn.chatgpt.com/docs/hooks) · [Claude Code 훅](https://code.claude.com/docs/en/hooks#sessionstart)

## 로컬 용량 확인과 정리

`workflow storage`는 기본 checkout의 위키·사람의 메모·체크포인트·worktree와 현재 checkout의
프로젝트 볼륨 크기를 보여 준다.
심볼릭 링크를 따라가지 않으며, 접근 오류가 있거나 항목 20,000개를 넘기면 `partial`로 표시한다.

`workflow cleanup --older-than 30`은 `checkpoint --complete`로 완료한 뒤 30일이 지난
체크포인트만 미리 보여 준다. 삭제할 목록을 확인한 뒤 같은 명령에 `--apply --preview-id <preview_id>`를 붙인다.
`<preview_id>`는 미리보기의 `preview_id` 값으로 바꾼다. 경로·기간·후보·내용이 달라지면 중단하고 다시 검토한다.
진행 중인 체크포인트, 사용자가 작성한 위키와 문서, 세션 메모와 worktree는 원래 위치에 남는다.
Git 추적에 포함된 파일은 정리 후보에서 제외한다.

## 로컬 검증 결과

임시 설치본과 가짜 Git 프로젝트로 Codex CLI 0.177.1의 새 읽기 전용 세션을 비교했다.
현재 설정, 근거 ADR, 다음 미검증 작업을 묻고, 과거 문서 42개와 별도 세션 메모 18개를 양쪽에 동일하게 두었다.
두 세션 모두 현재 값과 근거, 다음 작업을 정확히 찾았다. 하네스를 쓴 세션은 실제 설치본의
`workflow context`를 호출한 뒤 위키와 원문을 확인했다.

| 조건 | 셸 호출 | 누적 입력 토큰 |
|---|---:|---:|
| 기본 파일 검색 | 3 | 54,493 |
| 하네스에서 인계·위키 조회 후 원문 확인 | 2 | 39,991 |

입력 토큰에는 캐시된 토큰이 포함된다. 작은 초기 시험에서는 기존 설치본과 시험용 런처의
경로가 겹쳐 하네스 쪽에 호출이 더 생겼다. 위 표는 임시 설치본의 정확한 경로를 지정한
후속 시험의 관찰값이며 다른 저장소나 클라이언트에는 별도 검증이 필요하다.
