"""The planner package may import only the standard library and itself.

The Crews that work on this repository, and the check that gates every pull
request, have plain python3 with nothing installed. Keeping the planner free of
third-party imports keeps it testable there.
"""
import ast
import sys
import unittest
from pathlib import Path

PLANNER = Path(__file__).resolve().parents[1] / "energy_automation" / "planner"
ALLOWED = set(sys.stdlib_module_names) | {"energy_automation"}


def imported_modules(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


class StdlibOnly(unittest.TestCase):
    def test_planner_imports_only_the_standard_library(self):
        for path in sorted(PLANNER.rglob("*.py")):
            with self.subTest(path=path.name):
                self.assertEqual(imported_modules(path) - ALLOWED, set())

    def test_planner_does_not_import_the_legacy_modules(self):
        for path in sorted(PLANNER.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
                if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    with self.subTest(path=path.name, module=node.module):
                        self.assertTrue(
                            not node.module.startswith("energy_automation")
                            or node.module.startswith("energy_automation.planner"))


if __name__ == "__main__":
    unittest.main()
