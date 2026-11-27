from __future__ import annotations

import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class VendorSuiteTests(unittest.TestCase):
    """检查依赖与样例齐备；vendor 原始用例由 run_tests.cmd 第二步独立运行。"""

    def test_vendor_sources_are_present(self) -> None:
        vault = REPO_ROOT / "vendor" / "memory_vault"
        self.assertTrue((vault / "__init__.py").is_file())
        self.assertTrue((REPO_ROOT / "vendor" / "samples" / "book" / "001-第一章-雾灯镇.md").is_file())
        self.assertTrue((REPO_ROOT / "samples" / "book" / "003-第三章-雾散.md").is_file())


if __name__ == "__main__":
    unittest.main()
