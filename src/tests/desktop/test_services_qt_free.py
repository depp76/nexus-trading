"""tests/test_services_qt_free.py — services/ (web migration step 1, roadmap 4-1,
2026-12-17) is the app's work without Qt: the desktop threads and the web server
call the same functions, so the package imports nothing from PyQt, ui or threads
and runs without a QApplication."""
import ast
import unittest
from pathlib import Path


SRC = Path(__file__).resolve().parents[2]
FORBIDDEN = ("PyQt6", "matplotlib", "ui", "threads")


def _imported_modules(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module)
    return out


class TestServicesLayer(unittest.TestCase):
    def test_no_module_imports_qt_or_a_screen(self):
        files = list((SRC / "services").glob("*.py"))
        self.assertTrue(files)
        bad = {f"{p.name}: {m}" for p in files for m in _imported_modules(p)
               if m.split(".")[0] in FORBIDDEN}
        self.assertEqual(bad, set())


