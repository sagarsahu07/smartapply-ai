"""Static guards for the Phase 6 UI clean-up (source scan only; this is not a rendering test)."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿⭐✅️]")
DEV_PHRASES = ("later phase", "later phases", "coming soon", "ui state previews", "when sending is added")


def _sources() -> list[Path]:
    return [ROOT / "app.py", *sorted((ROOT / "views").glob("*.py")), *sorted((ROOT / "ui").glob("*.py"))]


class UiPolish(unittest.TestCase):
    def test_no_emoji_in_ui_source(self) -> None:
        offenders = [f"{p.name}:{n}" for p in _sources() for n, line in enumerate(p.read_text("utf-8").splitlines(), 1) if EMOJI.search(line)]
        self.assertEqual(offenders, [])

    def test_no_developer_only_text_in_ui_source(self) -> None:
        offenders = [
            f"{p.name}: {phrase}"
            for p in _sources()
            for phrase in DEV_PHRASES
            if phrase in p.read_text("utf-8").lower()
        ]
        self.assertEqual(offenders, [])

    def test_icons_are_material_symbols(self) -> None:
        text = (ROOT / "ui" / "navigation.py").read_text("utf-8")
        icons = re.findall(r'Route\("[a-z_]+", "[^"]+", "([^"]*)"', text)
        self.assertEqual(len(icons), 9)  # dashboard + 4 steps + history + settings + 2 hidden workspaces
        for icon in icons:
            self.assertRegex(icon, r"^:material/[a-z_]+:$")


if __name__ == "__main__":
    unittest.main()
