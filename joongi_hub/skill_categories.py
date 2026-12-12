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
    "development-workflows": (
        "LLM Wiki provenance session history long-term memory resume handoff "
        "위키 전략 세션 출처 장기 기억 기존 작업 이어서 재개 설계 이유 배경 설계했지"
    ),
}


def builtin_categories(name):
    return list(BUILTIN_CATEGORIES.get(name, ()))
