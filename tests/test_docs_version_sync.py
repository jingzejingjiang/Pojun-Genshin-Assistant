"""Keep release docs honest: version, README and AGENT_MAP must move together."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pojun import __version__


class TestDocsVersionSync(unittest.TestCase):
    def test_readme_and_agent_map_match_package_version(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        agent_map = (ROOT / "AGENT_MAP.md").read_text(encoding="utf-8")
        self.assertIn(f"v{__version__}", readme)
        self.assertIn(f"v{__version__}", agent_map)
        self.assertIn("AGENT_MAP.md", readme)
        self.assertIn("最后更新", agent_map)


if __name__ == "__main__":
    unittest.main()
