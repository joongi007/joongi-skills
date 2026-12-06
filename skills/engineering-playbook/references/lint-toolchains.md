# 언어별 린트·포맷 도구 (PLAYBOOK §22)

각 명령은 해당 언어를 사용하는 프로젝트의 예시다. 먼저 빌드 파일과 기존 CI에서 현재 검사 명령을 확인한다. 새로 구성한다면 포맷 검사, 린트, 컴파일·타입 검사 중 어떤 명령이 무엇을 확인하는지 개발 문서에 적고 로컬과 PR CI에서 같은 설정을 사용한다. 한 도구가 여러 역할을 맡아도 된다.

## 목차

- [Rust](#rust) · [Python](#python) · [Go](#go) · [Java](#java)
- [C와 C++](#c와-c) · [C#](#c) · [JavaScript와 TypeScript](#javascript와-typescript)
- [다른 언어와 멀티언어 프로젝트](#다른-언어와-멀티언어-프로젝트)

## Rust

Cargo workspace 루트에서 rustfmt와 Clippy를 사용한다. `rust-toolchain.toml`로 쓰는 toolchain과 `rustfmt`, `clippy` 컴포넌트를 맞추고, `rustfmt.toml`과 lint 수준 설정은 저장소에서 관리한다.

```bash
cargo fmt --all -- --check
cargo clippy --workspace --all-targets
```

`--all-targets`는 테스트·예제 같은 Cargo 대상까지 검사한다. 타깃 플랫폼과 Cargo feature 조합은 실제 지원 범위에 맞춰 별도로 선택한다. 함께 켤 수 없는 feature가 있으면 `--all-features` 대신 지원하는 조합을 나눠 검사한다. 경고까지 실패 처리하려면 프로젝트 설정이나 `-- -D warnings`로 적용 범위를 명시한다. [rustfmt](https://github.com/rust-lang/rustfmt#checking-style-on-a-ci-server) · [Clippy](https://doc.rust-lang.org/clippy/usage.html)

## Python

개발 가상환경에서 `ruff check .`와 `ruff format --check .`를 실행한다. `target-version`은 최소 지원 Python 버전과 맞춘다. Black·isort를 이미 쓰는 프로젝트에서는 기존 역할을 확인하고 포맷과 import 정리 규칙이 충돌하는 경우만 조정한다.

타입 검사기로 mypy나 Pyright를 채택했다면 해당 프로젝트 설정대로 별도 실행한다. 예를 들어 mypy에 `files`를 지정했다면 프로젝트 루트에서 `mypy`를 실행한다. 자동 수정은 선택한 도구의 수정 명령으로 로컬에서 적용하고 diff를 확인한다. [Ruff 설정](https://docs.astral.sh/ruff/settings/#target-version) · [Ruff 포맷](https://docs.astral.sh/ruff/formatter/) · [mypy](https://mypy.readthedocs.io/en/stable/command_line.html)

## Go

Go toolchain 버전을 맞추고 모듈 루트에서 `gofmt`와 `go vet`을 실행한다. `gofmt -l`은 포맷이 필요한 파일명을 출력하므로 CI에서는 출력이 비어 있는지도 확인해야 한다. 다음 `cmd`, `internal`은 직접 관리하는 디렉터리 이름으로 바꾼다.

```bash
unformatted=$(gofmt -l cmd internal) || exit 1
if [ -n "$unformatted" ]; then
  printf '%s\n' "$unformatted" >&2
  exit 1
fi
go vet ./...
```

`go test ./...`는 관련 테스트와 함께 실행한다. 모듈이 여러 개라면 검사 진입점에서 대상 모듈을 명시한다. 빌드 태그·`GOOS`·`GOARCH`에 따라 바뀌는 코드는 실제 지원 조합에서 검사한다. [gofmt](https://pkg.go.dev/cmd/gofmt) · [go vet](https://pkg.go.dev/cmd/go#hdr-Report_likely_mistakes_in_packages)

## Java

기존 Gradle 또는 Maven 빌드에 붙인다. 새 설정에서는 Spotless에 팀이 선택한 포매터(예를 들어 google-java-format)를 연결하고 추가 소스 규칙은 Checkstyle에 둔다. 두 도구의 import 순서 같은 규칙을 일치시킨다.

- Gradle은 Java·Spotless·Checkstyle 플러그인을 설정한 뒤 `./gradlew spotlessCheck check`로 확인한다. Checkstyle은 `check`에서 main·test 소스 세트를 검사한다.
- Maven은 `./mvnw spotless:check checkstyle:check`로 각각 확인할 수 있다. 두 검사 goal을 빌드 단계에 연결했다면 CI에서 `./mvnw verify`를 공통 진입점으로 사용할 수 있다.

예시는 저장소에 wrapper가 있을 때의 명령이다. JDK와 플러그인 버전을 고정하고 멀티모듈 프로젝트에서는 검사 대상 모듈을 확인한다. [Gradle Spotless](https://github.com/diffplug/spotless/tree/main/plugin-gradle) · [Gradle Checkstyle](https://docs.gradle.org/current/userguide/checkstyle_plugin.html) · [Maven Spotless](https://github.com/diffplug/spotless/tree/main/plugin-maven) · [Maven Checkstyle](https://maven.apache.org/plugins/maven-checkstyle-plugin/check-mojo.html)

## C와 C++

직접 관리하는 소스·헤더는 `.clang-format`으로 포맷하고, `.clang-tidy`의 검사 규칙과 실제 컴파일러의 경고 수준을 빌드 설정에 기록한다. Clang과 GCC는 `-Wall -Wextra`, MSVC는 `/W4`부터 검토할 수 있다. C와 C++ 각각에 적용 가능한 검사만 선택한다.

다음은 CMake와 Ninja를 쓰는 프로젝트의 C 예시다. C++에서도 같은 명령을 쓰되 `src/main.cpp`, `include/app.hpp`처럼 실제 소스와 헤더에 맞춘다.

```bash
clang-format --style=file --dry-run --Werror src/main.c include/app.h
cmake -S . -B build -G Ninja -DCMAKE_EXPORT_COMPILE_COMMANDS=ON
cmake --build build
clang-tidy -p build src/main.c
```

헤더는 해당 헤더를 포함하는 번역 단위의 컴파일 옵션으로 분석한다. `compile_commands.json`이 실제 include·매크로·컴파일러 옵션을 담는지 확인하고, 검사할 빌드 설정별로 데이터베이스를 생성한다. 생성 헤더가 필요하면 먼저 생성한다. 필수 진단은 `.clang-tidy`의 `WarningsAsErrors`에서 정한다. [clang-format](https://clang.llvm.org/docs/ClangFormat.html) · [clang-tidy](https://clang.llvm.org/extra/clang-tidy/) · [CMake 컴파일 데이터베이스](https://cmake.org/cmake/help/latest/variable/CMAKE_EXPORT_COMPILE_COMMANDS.html)

## C#

`global.json`으로 .NET SDK를 맞추고 `.editorconfig`에서 공백·스타일·분석기 진단 수준을 관리한다. 예시의 `App.sln`을 실제 솔루션이나 프로젝트 경로로 바꾼다.

```bash
dotnet format whitespace App.sln --verify-no-changes
dotnet build App.sln
```

빌드에서 실행되는 Roslyn 분석기는 프로젝트의 `AnalysisLevel`과 진단 수준으로 관리한다. 사용 중인 SDK와 target framework에서 분석기가 활성화되는지 확인하고, IDE 스타일 진단까지 빌드에 포함하려면 `EnforceCodeStyleInBuild`와 해당 규칙 수준을 설정한다. CI에서 차단할 진단은 프로젝트 설정에 명시한다. [dotnet format](https://learn.microsoft.com/en-us/dotnet/core/tools/dotnet-format) · [.NET 빌드 분석기 설정](https://learn.microsoft.com/en-us/dotnet/core/project-sdk/msbuild-props#code-analysis-properties)

## JavaScript와 TypeScript

프로젝트에 고정된 ESLint로 린트하고, Prettier를 쓰면 `prettier --check .`로 포맷을 확인한다. ESLint 설정 형식과 플러그인은 설치한 버전에 맞추고, 브라우저·Node·테스트 환경의 전역 이름은 해당 파일 범위에서 설정한다. TypeScript는 `tsconfig.json` 기준의 타입 검사 명령도 실행한다. 일반적인 단일 프로젝트에서는 `tsc --noEmit`을 쓸 수 있다. 기존 프로젝트에 strict 모드를 도입할 때는 현재 오류와 새 오류를 구분한다. [ESLint](https://eslint.org/docs/latest/use/command-line-interface) · [Prettier](https://prettier.io/docs/cli) · [TypeScript noEmit](https://www.typescriptlang.org/tsconfig/noEmit.html)

## 다른 언어와 멀티언어 프로젝트

Kotlin은 [ktlint](https://pinterest.github.io/ktlint/latest/)와 [detekt](https://detekt.dev/docs/gettingstarted/gradle/), Swift는 [swift-format](https://github.com/swiftlang/swift-format), Ruby는 [RuboCop](https://docs.rubocop.org/rubocop/usage/basic_usage.html)처럼 해당 생태계에서 유지되는 도구를 검토한다.
멀티언어 저장소는 패키지나 모듈별 검사 명령을 하나의 개발 진입점에서 호출하고, 실제로 사용하는 SDK만 준비한다. 검사 설정·공통 코드·생성기가 바뀌면 영향을 받는 모듈도 실행한다. 새 검사를 연결했을 때는 포맷이 어긋난 입력과 대표 린트 위반을 각각 실패로 잡는지 한 번 확인한다.
