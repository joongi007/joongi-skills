# 시각 작업과 게임 도구

| 작업 | 프로젝트에 맞는 도구 선택과 검증 |
|---|---|
| UI 전환 효과 | [transitions.dev](https://github.com/Jakubantalik/transitions.dev)에서 상태 전환을 비교한다. `applying-design-systems`의 `references/product-ux.md`에서 모션 축소와 사용 조건을 확인한다. |
| 3D 모델링·리깅·애니메이션 | 장면을 만든 도구에서 모델과 렌더를 확인한다. [Blender CLI](https://docs.blender.org/manual/en/4.5/advanced/command_line/arguments.html), [Maya 배치 렌더](https://help.autodesk.com/cloudhelp/2025/ENU/Maya-Rendering/files/GUID-8A51B291-706A-434F-B97D-A3720A525E24.htm), [3ds Max Batch](https://help.autodesk.com/cloudhelp/2025/ENU/3DSMax-Batch/files/GUID-48A78515-C24B-4E46-AC5F-884FBCF40D59.htm)를 해당 프로젝트에서 사용한다. 형상·리깅·재질을 미리보기와 함께 검수한다. |
| 절차형 3D·애셋 교환 | Houdini의 노드 그래프를 처리하려면 [Houdini 스크립팅](https://www.sidefx.com/docs/houdini/hom/commandline.html)을, Three.js에서 코드로 3D를 구성하려면 Hub의 `building-procedural-3d`를 참고한다. glTF/GLB 산출물은 [Khronos glTF Validator](https://github.com/KhronosGroup/glTF-Validator)로 검사하고, 목적지에서 다시 열어 재질·스케일·애니메이션을 확인한다. |
| 2D 게임·픽셀 아트 | 프로젝트의 [Godot CLI](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html), [Unity](https://docs.unity3d.com/Manual/EditorCommandLineArguments.html), [GameMaker](https://manual.gamemaker.io/monthly/en/Introduction/Compiling.htm) 또는 웹 게임의 [Phaser](https://phaser.io/oss/docs/) 빌드 흐름을 사용한다. 스프라이트는 원본에 맞춰 [Aseprite](https://aseprite.org/docs/cli/)나 [Pixelorama](https://pixelorama.org/user_manual/cli/)로 내보내고 실제 장면에서 프레임·피벗·충돌 영역을 확인한다. |
| 3D 게임·웹 3D | 프로젝트 엔진의 테스트로 플레이 가능한 빌드를 확인한다. [Unreal 자동화 테스트](https://dev.epicgames.com/documentation/en-us/unreal-engine/automation-test-framework-in-unreal-engine), [Unity 테스트](https://docs.unity.com/en-us/engine/6000.7/manual/programming-environment/test-framework-introduction/running-tests/run-tests-from-command-line), [Godot CLI](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html)가 해당한다. 브라우저용 3D는 기존 [PlayCanvas](https://developer.playcanvas.com/user-manual/)·Three.js 흐름에서 재질·스케일·카메라·프레임 시간을 확인한다. |
| UI 개발·디자인 시스템 | 프로젝트 컴포넌트와 토큰을 우선한다. [Storybook](https://storybook.js.org/docs/writing-tests/accessibility-testing)이나 Vue 프로젝트의 [Histoire](https://histoire.dev/guide/vue3/stories.html)처럼 기존 컴포넌트 예제를 열어 상태별 UI를 확인한다. 브라우저 동작은 [Playwright](https://playwright.dev/docs/test-snapshots)나 [Cypress](https://docs.cypress.io/)로 검증한다. |
| UX 검수·프로토타입 | [Figma](https://developers.figma.com/docs/figma-mcp-server/), [Penpot](https://help.penpot.app/), [Sketch](https://www.sketch.com/docs/)에서 관리하는 디자인 원본과 실제 화면을 대조한다. 사용자가 완료할 흐름·키보드·모바일·실패 상태를 확인한다. 필요하면 공유 권한 안에서 디자인을 읽거나 [Excalidraw](https://github.com/excalidraw/excalidraw)로 흐름을 그린다. |

장면 파일을 다른 도구로 열어야 하면 원본을 보관한다. 내보내기 전에 리깅·노드·플러그인·재질 중
이동할 수 있는 범위를 확인하고, 내보낸 결과물은 목적지 도구에서 검수한다.
배치 작업을 고를 때는 설치 버전·라이선스·렌더러·운영체제와 필요한 CPU/GPU를 확인한다.

## 공개 사용 사례

- 애니메이션 영화 *Flow* 제작팀은 Blender를 사용했다. Bytten Studio는 *Cassette Beasts*를 Godot로 개발했고,
  *Undead West*의 개발자는 Aseprite로 스프라이트와 환경 타일을 만들었다.
  [Flow 감독 인터뷰](https://www.skwigly.co.uk/gints-zilbalodis-flow/) · [Bytten Studio 인터뷰](https://godotengine.org/article/godot-showcase-cassette-beasts/)
  · [Undead West 제작 일지](https://store.steampowered.com/news/posts/?enddate=1731511214&feed=steam_community_announcements)
- IBM Carbon은 React 컴포넌트의 Storybook을 공개하고 있다. 싱가포르 GovTech의 Singpass 팀은 Figma를
  디자인 작업에 사용한다고 공개했다.
  [Carbon의 Storybook](https://react.carbondesignsystem.com/) · [GovTech 사례](https://www.figma.com/customers/how-govtech-singapore-teams-use-figma/)

## Shelf에서 찾은 도구

- [open-design](https://github.com/nexu-io/open-design), [diagram-design](https://github.com/cathrynlavery/diagram-design),
  [snapdom](https://github.com/zumerlab/snapdom)은 Hub의 디자인·다이어그램 스킬에서 용도별로 참고한다.
  디자인 토큰과 DOM 일부 캡처는 필요한 부분만 사용한다.
- [awesome-playcanvas](https://github.com/playcanvas/awesome-playcanvas)와
  [SpriteCook 스프라이트 스택 가이드](https://www.spritecook.ai/blog/sprite-stacking-pixel-art)는
  엔진·제작 기법을 찾는 자료다. [h3-game-sprites](https://github.com/gary149/h3-game-sprites)는
  외부 영상 생성이 포함된 제작 스킬 후보이며 입력 이미지 전송·비용·산출물 권리를 먼저 확인한다.
- [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp)는 성능 트레이스나
  DevTools 검사에 추가 가치가 있다. 기존 Hub의 격리 Playwright로 화면과 동작을 확인한 뒤 필요한 경우 검토한다.
  연결한 브라우저의 내용을 MCP 클라이언트가 볼 수 있으므로 별도 테스트 프로필과 대상 사이트를 사용한다.
- [mcp-for-blender](https://github.com/ahujasid/mcp-for-blender)와
  [blender-skills](https://github.com/arjun988/blender-skills)는 Blender 작업의 선택형 후보로 기록한다.
  해당 MCP는 실행 중인 Blender에서 임의 Python을 실행할 수 있다. 자동화는 우선 검토한 스크립트와
  프로젝트 파일만 제공하는 별도 Blender 작업에서 시작한다. 출처를 모르는 `.blend`의 스크립트 자동 실행은
  끄고 실행 프로세스의 파일·네트워크 범위를 확인한다. [Blender 스크립트 보안](https://docs.blender.org/manual/en/4.5/advanced/scripting/security.html)
