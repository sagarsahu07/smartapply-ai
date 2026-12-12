"""SmartApply AI branding: the logo files in ui/assets, ready to drop into any page.

The logo lives in three real SVG files (not screenshots): `logo.svg` (icon + name, for light backgrounds),
`logo-white.svg` (for dark/gradient backgrounds) and `logo-icon.svg` (icon only, for small spaces).
They are embedded as data-URI images, so several copies on one page never clash and no file server is needed.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
VARIANTS = {"full": "logo.svg", "white": "logo-white.svg", "icon": "logo-icon.svg"}
ALT = "SmartApply AI"


def asset_path(variant: str = "full") -> Path:
    return ASSETS_DIR / VARIANTS[variant]


@lru_cache(maxsize=None)
def _data_uri(variant: str) -> str:
    try:
        raw = asset_path(variant).read_bytes()
    except OSError:  # branding must never break a page
        return ""
    return "data:image/svg+xml;base64," + base64.b64encode(raw).decode("ascii")


def logo_html(variant: str = "full", height: int = 40) -> str:
    """An <img> for the logo at the given pixel height (width follows the artwork). Empty if the file is missing."""
    uri = _data_uri(variant)
    if not uri:
        return ""
    return f'<img class="sa-logo sa-logo-{variant}" src="{uri}" alt="{ALT}" style="height:{int(height)}px;width:auto;display:block">'
