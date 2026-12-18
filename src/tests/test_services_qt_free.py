"""tests/test_services_qt_free.py — services/ (web migration step 1, roadmap 4-1,
2026-12-17) is the app's work without Qt: the desktop threads and the web server
call the same functions, so the package imports nothing from PyQt, ui or threads
and runs without a QApplication."""
import ast
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.subprocess_isolation import child_env

SRC = Path(__file__).resolve().parents[1]


def _imported_modules(path: Path) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module)
    return out


FORBIDDEN = ("PyQt6", "matplotlib", "ui", "threads")


class TestServicesLayer(unittest.TestCase):
    def test_no_module_imports_qt_or_a_screen(self):
        """Back from tests/desktop (gemini.md 2026-12-18 P1): a layer rule of kept code."""
        files = list((SRC / "services").glob("*.py"))
        self.assertTrue(files)
        bad = {f"{p.name}: {m}" for p in files for m in _imported_modules(p)
               if m.split(".")[0] in FORBIDDEN}
        self.assertEqual(bad, set())

    def test_data_access_goes_through_data_fetcher(self):
        """As the thread modules (CLAUDE.md, gemini.md #1): no `data.*` import."""
        bad = {f"{p.name}: {m}" for p in (SRC / "services").glob("*.py")
               for m in _imported_modules(p) if m == "data" or m.startswith("data.")}
        self.assertEqual(bad, set())

    def test_importing_the_services_loads_no_qt(self):
        code = ("import sys, services.universe, services.chart, services.account, services.position_calc, "
                "services.assets, services.asset_kpis, services.dashboard, services.history, services.strategy, "
                "services.dart_sync, services.strategy_check; "
                "print(sorted({m.split('.')[0] for m in sys.modules} & {'PyQt6', 'ui', 'threads'}))")
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run([sys.executable, "-c", code], cwd=SRC, env=child_env(tmp),
                                 capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "[]")

    def test_the_dart_collector_loads_at_its_first_call(self):
        """gemini.md 2026-12-18 P1: data_fetcher imported data.dart.sync (its migrations and the
        segment readers) for every process; the collector is loaded when it runs."""
        code = ("import sys, data_fetcher, services.dart_sync; "
                "print(sorted(m for m in ('data.dart.sync', 'data.dart.migrations', 'data.dart.segments') "
                "if m in sys.modules))")
        with tempfile.TemporaryDirectory() as tmp:
            out = subprocess.run([sys.executable, "-c", code], cwd=SRC, env=child_env(tmp),
                                 capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip().splitlines()[-1], "[]")


class TestUniverseServiceWithoutQt(unittest.TestCase):
    """The functions answer through return values and plain callbacks."""

    def test_load_universe_reports_progress_parts_and_failures(self):
        from services import universe

        def market(name, top_n, progress_cb):
            progress_cb(1, 1)
            if name == "KOSDAQ":
                raise RuntimeError("down")
            return [{"ticker": "005930", "market": name}]
        progress, parts = [], []
        with patch("services.universe.fetch_market_data", side_effect=market):
            rows, failed = universe.load_universe(("KOSPI", "KOSDAQ"), include_indices=False,
                                                  on_progress=lambda *a: progress.append(a),
                                                  on_part=lambda part, data: parts.append(part))
        self.assertEqual([r["ticker"] for r in rows], ["005930"])
        self.assertEqual(failed, ["KOSDAQ"])
        self.assertEqual(parts, ["KOSPI"])
        self.assertIn(("KOSPI", 1, 1), progress)
        self.assertIn("KOSDAQ", universe.failed_parts_text(failed))

    def test_fetch_single_never_raises(self):
        from services import universe
        with patch("services.universe.fetch_single_stock", side_effect=ValueError("boom")):
            self.assertEqual(universe.fetch_single("KOSPI", "005930"), (None, "boom"))

    def test_refresh_quotes_writes_into_the_rows_and_returns_the_error(self):
        import data_fetcher
        from services import universe
        rows = [{"ticker": "005930", "market": "KOSPI", "price": 100.0, "changes": {}}]
        with patch.object(data_fetcher, "get_kr_quotes", return_value={}), \
                patch.object(data_fetcher, "refresh_close_only_rows", return_value=False), \
                patch.object(data_fetcher, "attach_market_pulse", return_value=False):
            error = universe.refresh_quotes(rows, on_status=lambda text: None)
        self.assertIn("Naver/KIS/Yahoo", error)
        self.assertEqual(rows[0]["price"], 100.0)
