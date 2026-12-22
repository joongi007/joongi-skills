"""Bundled skill categories shared by the installer and Hub catalog."""

CATEGORIES = ("development", "documentation", "design", "tools")
BUILTIN_CATEGORIES = {
    "engineering-playbook": ("development", "documentation"),
    "development-workflows": ("development", "documentation"),
    "usual-korean": ("documentation",),
    "applying-design-systems": ("design",),
    "creating-diagrams": ("design", "documentation"),
    "building-procedural-3d": ("design", "development"),
}
BUILTIN_SEARCH_ALIASES = {
    "applying-design-systems": (
        "transitions.dev CSS transition motion UI 모션 전환 효과 패널 열기 닫기 "
        "저장 완료 애니메이션 모션 축소 prefers-reduced-motion"
    ),
    "engineering-playbook": (
        "NVIDIA garak LLM AI 신뢰성 정보 노출 환각 에이전트 도구 선택 권한 "
        "DeepSeek 3FS RDMA AI 학습 인프라 분산 스토리지 병렬 저장 워커 체크포인트 "
        "checkpointing checkpoint distributed storage 복구 재개 "
        "docs documentation 문서 관리 정본 설계 문서 정합성 "
        "PR issue 코드 리뷰 일정 관리 문서 파일 시트 브라우저 탭 "
        "Sigma NeuVector CVE cvelistV5 Linux 서버 보안 점검 비밀 유출 커밋 이력 "
        "Semgrep Gitleaks Trivy Cloudflare security-audit-skill 보안 검수"
    ),
    "usual-korean": ("메일 이메일 email 문구",),
    "development-workflows": (
        "notes 메모 노트 세션 기록 LLM Wiki provenance session history "
        "long-term memory resume handoff "
        "위키 전략 세션 출처 장기 기억 기존 작업 이어서 재개 설계 이유 배경 설계했지 "
        "media 미디어 인터뷰 장면 타임스탬프 transcript timestamp interview scenes captions "
        "영상 동영상 음향 효과음 편집 자막 전사 video audio sound subtitles "
        "Agent-Reach yt-dlp claude-video earshot OpenMontage "
        "professional toolkits delegation 툴킷 직군 하위 작업자 "
        "Blender 블렌더 블랜더 Maya 마야 Houdini 후디니 3ds Max modeling glTF 모델링 "
        "게임 스프라이트 Aseprite Pixelorama Godot PlayCanvas Unreal 언리얼 Unity 유니티 GameMaker "
        "sprite sheet game development UI UX accessibility Storybook Figma frontend backend "
        "Penpot Cypress 프론트엔드 백엔드 접근성 OpenAPI Protobuf MySQL "
        "Sketch Histoire Phaser Spectral SQL Server OpenTelemetry Grafana Datadog "
        "DuckDB BigQuery Pandoc MarkItDown FreeCAD SOLIDWORKS PulseView rosbag2 Foxglove OpenCV "
        "AI 엔지니어링 모델 평가 MLflow Label Studio CVAT "
        "로봇 알고리즘 하드웨어 전자회로 PCB KiCad Altium 센서 캘리브레이션 센서 보정 ROS 2 "
        "robotics sensor calibration MuJoCo Gazebo Webots Saleae LeRobot "
        "데이터 분석 QA 관측성 SRE 문서화 technical writing 테크니컬 라이팅"
    ),
}


def builtin_categories(name):
    return list(BUILTIN_CATEGORIES.get(name, ()))
