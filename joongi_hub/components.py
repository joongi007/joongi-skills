"""Installed features are selected by the owner, independent of project profiles."""

import json
from pathlib import Path

from scripts.install_manager import COMPONENTS, selection


def installed(source_root=None):
    marker = (
        Path(source_root) / "joongi_hub/installed-components.json"
        if source_root
        else Path(__file__).with_name("installed-components.json")
    )
    if not marker.exists():
        # Full source checkout or an existing, pre-selection install.
        return COMPONENTS
    return tuple(selection(json.loads(marker.read_text(encoding="utf-8"))))
