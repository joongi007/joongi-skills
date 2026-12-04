"""Bundled skill categories shared by the installer and Hub catalog."""

CATEGORIES = ("development", "documentation", "design", "tools")
BUILTIN_CATEGORIES = {
    "engineering-playbook": ("development", "documentation"),
    "usual-korean": ("documentation",),
    "applying-design-systems": ("design",),
    "creating-diagrams": ("design", "documentation"),
    "building-procedural-3d": ("design", "development"),
}


def builtin_categories(name):
    return list(BUILTIN_CATEGORIES.get(name, ()))
