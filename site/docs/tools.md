# MCP 목록

여기서는 **기본 도구와 연결할 수 있는 서비스**를 안내합니다. MCP Hub를 설치했다면 내 PC에 등록한 서버를 [관리 화면](start.md#관리-화면-열기)의 **MCP 연결**에서 확인하세요. 처음에는 외부 서버 목록이 비어 있습니다.

| 사용 시점 | 제공하는 기능 |
|---|---|
| 기본 설치 직후 | 공용 stdio 연결에 `joongi-hub` 하나를 등록합니다. [기본 도구 30개](#hub-도구-상세)로 스킬 검색, 서버 목록 조회, 자원 확인 등을 할 수 있습니다. |
| 직접 준비한 뒤 | [코드 그래프와 브라우저](#준비해서-쓰는-코드브라우저-도구)는 프로젝트나 실행 환경을 먼저 설정합니다. |
| 서버를 등록하고 인증한 뒤 | [Notion·GitHub 등 외부 서비스](#직접-등록하는-외부-서비스)를 연결합니다. [Notion 등록과 로그인](mcp.md#추천-mcp에서-시작하기) |

## 설치하면 바로 쓰는 Hub 도구

[설치한 구성](install.md#설치-구성-바꾸기)에 따라 에이전트가 보는 도구가 다릅니다. **MCP Hub만** 설치하면 내 스킬과 외부 도구를 직접 연결합니다. **로컬 실행 관리만** 설치하면 [자원 확인과 작업 요청](workspace.md#에이전트에-맡기기)에 필요한 도구가 보입니다. **스킬만** 처음 설치했다면 MCP 등록 없이 에이전트가 파일을 읽습니다.

에이전트에게 “Hub에서 한국어 스킬을 읽어 줘”, “등록한 MCP를 확인해 줘”처럼 요청하세요. [첫 요청과 정상 결과](start.md#설치하고-첫-연결-확인하기) · [분야별 도구 검색](toolkits.md)

## 직접 등록하는 외부 서비스

외부 서비스는 각 제공자의 주소와 로그인 조건을 확인한 뒤 등록합니다. 사용 가능한 도구는 서비스 정책, 클라이언트 승인, 계정 권한에 따라 달라집니다.
관리 화면의 **추천 MCP**에서는 Notion과 GitHub의 공식 주소를 등록 폼에 채울 수 있습니다. [추천 MCP에서 시작하기](mcp.md#추천-mcp에서-시작하기)

| 서비스 | 준비 사항과 연결 안내 |
|---|---|
| Notion | 공식 주소를 등록하고 OAuth로 로그인합니다. [Hub 연결 방법](mcp.md#notion-mcp) |
| GitHub | 원격 또는 로컬 MCP를 선택하고 필요한 도구와 권한을 설정합니다. [GitHub MCP](https://github.com/github/github-mcp-server) |
| Atlassian | Jira·Confluence 계정과 조직에서 허용한 접근 범위를 확인합니다. [Atlassian MCP](https://www.atlassian.com/platform/mcp) |
| Google Workspace | Gmail·Drive·Docs·Sheets·Calendar마다 서버 주소가 다릅니다. Google Cloud 프로젝트와 OAuth 설정을 서비스별로 확인합니다. [Google Workspace MCP](https://developers.google.com/workspace/guides/configure-mcp-servers) |
| Microsoft 365 | Work IQ의 조직 계정·권한 설정을 확인합니다. [Work IQ MCP](https://learn.microsoft.com/en-us/microsoft-365/copilot/extensibility/work-iq/mcp/overview) |
| Canva | Canva 개발자 포털에서 앱을 등록하고 Canva MCP와 OAuth를 설정합니다. [Canva MCP](https://www.canva.dev/docs/apps/mcp/access/) |
| Figma | 원격 서버에 접속할 수 있는 클라이언트인지 먼저 확인합니다. [Figma MCP](https://developers.figma.com/docs/figma-mcp-server/remote-server-installation/) |

[외부 MCP 등록과 승인 방법](mcp.md)

## 준비해서 쓰는 코드·브라우저 도구

| 이름 | 준비 사항과 용도 |
|---|---|
| [Python 코드 그래프](#python-코드-그래프-등록) | Hub에 동봉됩니다. 프로젝트를 등록해 Python 심볼, 호출 관계, 변경 영향 범위를 읽습니다. |
| [Code Review Graph](#code-review-graph) | 외부 패키지를 설치하고 프로젝트를 등록해 여러 언어의 코드 관계를 조회합니다. |
| [격리 Playwright](browser.md#격리-playwright) | Linux 또는 WSL에서 Docker와 허용 사이트를 설정합니다. 개인 프로필과 분리된 Chromium에서 웹을 조작합니다. |
| [개인 Windows Edge](browser.md#개인-windows-edge) | Windows Python과 Playwright 확장을 준비합니다. 기존 Edge 프로필의 로그인 권한으로 승인한 탭에서 작업합니다. |

### 코드 그래프를 쓰기 전에

아래 두 등록 명령은 Linux·WSL에서 실행합니다. `--register`는 임시 Hub에서 연결을 확인한 뒤 공용 범위에 저장합니다. 프로젝트도 쓰게 하려면 **프로젝트 범위 → 설정 → 가져올 공용 MCP**에서 그래프를 선택해 저장하세요.

### Python 코드 그래프 등록

클론한 Joongi Skills 저장소에서 아래 명령을 실행합니다. `/path/to/project`에는 분석할 Python 프로젝트의 경로를 넣으세요. 실행 전 설정만 보려면 `--register` 대신 `--print-config`를 사용합니다. 일반 사용자로 실행할 때 Landlock ABI 6 이상과 libseccomp가 있으면 Docker 없이 사용할 수 있습니다. 이 조건을 충족하지 않거나 클론이나 분석 대상이 WSL의 Windows 드라이브(`/mnt/c/` 등)에 있으면 Docker가 필요합니다. 먼저 `joongi-hub sandbox --prepare`를 실행하세요.

```bash
python3 scripts/check_code_graph.py --target /path/to/project --register
```

등록하고 연결하면 `graph_status`, `graph_index`, `graph_symbols`, `graph_context`, `graph_callers`, `graph_callees`, `graph_impact`를 검색할 수 있습니다.

### Code Review Graph

[Code Review Graph](https://github.com/tirth8205/code-review-graph)를 별도 Python 환경에 설치한 뒤 아래와 같이 등록합니다. 기본 격리 방식은 Docker입니다. `--python`은 패키지를 설치한 환경을 가리켜야 합니다.

```bash
joongi-hub sandbox --prepare
python3 scripts/check_review_graph.py --python /path/to/venv/bin/python \
  --read-root /path/to/project --register
```

다른 저장소도 허용하려면 `--read-root`를 반복하세요. 연결하면 분석 도구 7개와 프로젝트별 상태·색인 도구 2개가 표시됩니다. 에이전트가 호출할 때마다 `repo_root`로 분석할 저장소를 지정합니다. [등록과 색인 관리](https://github.com/joongi007/joongi-skills/blob/main/docs/operations/04-code-review-graph.md#공용-연결-설치)

## Hub 도구 상세

기본 설치에서 도구 설명을 줄이려면 **검색 설정 → 클라이언트 도구 목록 → 노출 방식 → 간소화**를 고르고 **검색 설정 저장**을 누른 뒤 에이전트를 다시 연결하세요. 기본 목록에는 검색·상세·스킬 조회·호출·서버 목록·연결·자원 확인 7개를 표시합니다. 프로젝트 실행 도구와 외부 Apps·Tasks는 조건에 따라 추가됩니다. 다른 기능은 검색해서 호출할 수 있습니다.

에이전트에게 “다른 출처는 그대로 두고 회사 스킬 폴더를 추가해 줘”라고 요청할 수도 있습니다. 에이전트가 설정을 바꾼 사이에 웹에서 저장하면 이전 설정으로 덮어쓰지 않도록 중단됩니다. **변경 취소·다시 읽기**를 누르고 최신 상태에서 다시 선택하세요.

- **검색과 호출**\
  스킬·서버·도구를 찾고, 상세 설명과 입력을 확인한 뒤 호출합니다. 검색어를 비우면 결과 한도 안에서 종류별로 먼저 한 개씩 보여 줍니다.\
  `hub_search`, `hub_get_item`, `hub_call`
- **스킬과 리소스 읽기**\
  선택한 스킬과 참조 파일, 검색으로 찾은 리소스를 읽습니다.\
  `hub_read_skill`, `hub_read_resource`
- **연결 확인**\
  현재 프로필과 등록 서버를 확인합니다. 공식 HTTPS 주소를 지정하면 새 서버 등록을 제안하고, 등록한 서버를 연결하면 도구를 가져옵니다.\
  `hub_status`, `hub_list_servers`, `hub_connect`
- **개발용 키 관리**\
  [비밀 관리](secrets.md)에서 프로젝트별 입력을 요청하고, 승인된 검사를 실행하거나 권한을 반납합니다.\
  `hub_secret`
- **프로젝트 등록과 첫 실행**\
  [한 번에 등록하고 실행하기](start.md#프로젝트를-한-번에-등록하고-실행하기)에서 실행 명령, 키 출처와 비용을 검토합니다. 미리보기나 등록만 요청할 수도 있습니다.\
  `hub_project_setup`
- **프로젝트 환경**\
  [개발 서버 실행](secrets.md)에서 필요한 변수 이름을 확인하고 일괄 입력을 요청하거나 승인된 구성을 시작하고 중지합니다.\
  `hub_environment`
- **로그인**\
  등록한 서비스의 로그인 상태를 확인하거나 로그인 링크를 요청합니다. 사용자가 서비스에서 권한을 승인합니다.\
  `hub_auth_status`, `hub_auth_start`, `hub_auth_poll`
- **호출 승인과 설정 화면**\
  [사용자 확인](mcp.md#승인은-어디에서-하나요)이 필요한 요청의 상태를 봅니다. 로컬 연결에서 승인함이나 설정 화면을 다시 열 수도 있습니다.\
  `hub_approval_request`, `hub_approval_status`, `hub_open_settings`
- **Hub 업데이트**\
  [에이전트에게 업데이트 맡기기](install.md#에이전트에게-업데이트-맡기기)에서 버전 확인과 실제 설치 요청의 차이, 자동 업데이트 설정을 확인하세요.\
  `hub_update`
- **스킬 관리**\
  [스킬 변경](skills.md#에이전트에게-설치-맡기기)을 제안하고 사용자가 승인한 계획을 한 번 적용합니다.\
  `hub_skills_status`, `hub_skills_plan`, `hub_skills_apply`
- **검색 설정과 사용 통계**\
  카테고리·출처 선택과 선택형 사용 통계를 관리합니다. 설정 변경과 초기화는 로컬 stdio 소유자 권한이 필요합니다.\
  `hub_catalog_status`, `hub_catalog_configure`, `hub_catalog_reset`, `hub_catalog_usage`, `hub_catalog_usage_reset`
- **로컬 실행 설정**\
  [실행 작업과 자원 관리](workspace.md)에서 프로젝트 구성과 공용 자원 정책을 검토합니다. 공용 한도와 모듈 상태는 읽기 전용으로 확인합니다. [선택 기능](modules.md)을 켜면 프로젝트에서 실측 통계나 공용 서비스 도구를 추가로 쓸 수 있습니다.\
  `hub_workspace_capacity`, `hub_module_propose`, `hub_workspace_configure`
- **3D 작업 기록**\
  3D 제작의 단계별 검토 기록에서 빠진 항목을 확인합니다.\
  `hub_3d_review`

실제로 등록한 서버와 연결 상태는 에이전트에게 “등록한 MCP와 연결 상태를 보여줘”라고 요청하거나 로컬 관리 화면에서 확인할 수 있습니다.

[에이전트에서 검색하고 호출하는 순서](mcp.md#에이전트에서-도구-찾기) · [Apps·Tasks·Prompts 지원 범위](reference.md#appstasksprompts)
