"""tests/test_review_2026_12_04_gemini.py — code review/gemini.md (2026-12-04),
group 1: threads/ never imports ui/ (P0, portfolio.split_calc), and direct
tests for the modules the review found without one (P2-6): ui/json_store.py,
ui/table_items.py, ui/field_inputs.py, threads/dart_threads.py. Group 2 (P0):
no import cycle inside strategy/trend_following (runner.run_backtest) or
data/dart (migrations / readonly out of store)."""
import pytest
import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QLineEdit, QTableWidget, QTableWidgetItem

app = QApplication.instance() or QApplication([])

SRC = Path(__file__).resolve().parents[1]


def _imported_modules(path: Path) -> set[str]:
    """Every module a file imports, at module level or inside a function."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module)
    return out


class TestLayers(unittest.TestCase):
    def test_threads_never_import_ui(self):
        bad = {f"{p.name}: {m}" for p in (SRC / "threads").glob("*.py")
               for m in _imported_modules(p) if m == "ui" or m.startswith("ui.")}
        self.assertEqual(bad, set())

    def test_portfolio_imports_no_qt_and_no_screen(self):
        for p in (SRC / "portfolio").glob("*.py"):
            for m in _imported_modules(p):
                self.assertFalse(m.split(".")[0] in ("PyQt6", "matplotlib", "ui", "threads"), f"{p.name}: {m}")

    def test_portfolio_has_no_tr_at_import(self):
        """The language switch does not reload portfolio/: a tr() constant would
        keep the language the app started in."""
        for p in (SRC / "portfolio").glob("*.py"):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    continue
                calls = [c for c in ast.walk(node) if isinstance(c, ast.Call) and getattr(c.func, "id", None) == "tr"]
                self.assertEqual(calls, [], f"{p.name}: tr() at line {node.lineno}")


def _package_graph(pkg: str) -> dict[str, set[str]]:
    """module -> the package's modules it imports, at module level or inside a
    function. `from pkg import sub` is an edge to pkg.sub only (the parent
    package's __init__ running first is not a dependency of the module)."""
    root = SRC.joinpath(*pkg.split("."))
    mods = {}
    for p in root.rglob("*.py"):
        name = ".".join(p.relative_to(SRC).with_suffix("").parts)
        mods[name.removesuffix(".__init__")] = p
    graph = {m: set() for m in mods}
    for m, p in mods.items():
        for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                subs = [f"{node.module}.{a.name}" for a in node.names if f"{node.module}.{a.name}" in mods]
                targets = subs if len(subs) == len(node.names) else [node.module, *subs]
            elif isinstance(node, ast.Import):
                targets = [a.name for a in node.names]
            else:
                continue
            graph[m].update(t for t in targets if t in mods and t != m)
    return graph


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Strongly connected components of more than one module (Tarjan)."""
    index, low, stack, on, out = {}, {}, [], set(), []

    def visit(v):
        index[v] = low[v] = len(index)
        stack.append(v)
        on.add(v)
        for w in graph[v]:
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                out.append(sorted(comp))

    for v in graph:
        if v not in index:
            visit(v)
    return out


class TestNoImportCycles(unittest.TestCase):
    def test_trend_following(self):
        self.assertEqual(_cycles(_package_graph("strategy.trend_following")), [])

    def test_dart(self):
        self.assertEqual(_cycles(_package_graph("data.dart")), [])

    def test_the_check_sees_a_cycle_made_inside_a_function(self):
        self.assertEqual(_cycles({"a": {"b"}, "b": {"a"}, "c": {"a"}}), [["a", "b"]])

    def test_store_imports_no_module_of_the_package(self):
        self.assertEqual({m for m in _imported_modules(SRC / "data" / "dart" / "store.py")
                          if m.startswith("data.")}, set())

    def test_a_reader_does_not_load_the_segment_readers(self):
        """query (imported at start-up through data_fetcher) and readonly leave
        migrations / segments (~0.4 s) to the first old file or segment read."""
        import subprocess
        import sys
        code = ("import sys; import data.dart.query; "
                "print(sorted(m for m in sys.modules if m in ('data.dart.migrations', 'data.dart.segments')))")
        out = subprocess.run([sys.executable, "-c", code], cwd=SRC, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "[]")


class TestJsonStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "sub", "state.json")

    def test_save_then_load_round_trips_and_leaves_no_temp_file(self):
        from ui.json_store import atomic_save_json, safe_load_json
        atomic_save_json(self.path, {"이름": "값", "n": [1, 2.5]})
        self.assertEqual(safe_load_json(self.path), {"이름": "값", "n": [1, 2.5]})
        with open(self.path, encoding="utf-8") as f:
            self.assertIn("이름", f.read())                 # not \\u-escaped
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["state.json"])

    def test_a_failed_save_keeps_the_old_file(self):
        from ui.json_store import atomic_save_json, safe_load_json
        atomic_save_json(self.path, {"ok": 1})
        with self.assertRaises(TypeError):
            atomic_save_json(self.path, {"bad": object()})
        self.assertEqual(safe_load_json(self.path), {"ok": 1})
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["state.json"])

    def test_missing_or_broken_file_gives_the_default(self):
        from ui.json_store import safe_load_json
        self.assertEqual(safe_load_json(self.path), {})
        self.assertEqual(safe_load_json(self.path, default=[]), [])      # only None means "a dict"
        self.assertEqual(safe_load_json(self.path, default=[1]), [1])
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{broken")
        self.assertEqual(safe_load_json(self.path, default={"d": 1}), {"d": 1})
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump([3], f)
        self.assertEqual(safe_load_json(self.path), [3])


class TestNumericItem(unittest.TestCase):
    @pytest.mark.ui
    def test_sorts_by_its_key_not_its_text(self):
        from ui.table_items import NumericItem
        t = QTableWidget(3, 1)
        self.addCleanup(t.deleteLater)
        for row, (text, key) in enumerate((("1,849,000", 1_849_000), ("999,000", 999_000), ("-5", -5))):
            t.setItem(row, 0, NumericItem(text, key))
        t.sortItems(0)
        self.assertEqual([t.item(r, 0).text() for r in range(3)], ["-5", "999,000", "1,849,000"])

    def test_beside_a_plain_item_it_falls_back_to_text(self):
        from ui.table_items import NumericItem
        a, b = NumericItem("b", 1), QTableWidgetItem("a")
        self.assertFalse(a < b)
        self.assertTrue(NumericItem("a", 9) < QTableWidgetItem("b"))

    def test_colspec_fields(self):
        from ui.table_items import ColSpec
        self.assertEqual(ColSpec._fields, ("key", "label", "min_width", "weight", "group", "scale"))


class TestFieldInputs(unittest.TestCase):
    def test_value_prefill(self):
        from ui.field_inputs import _fmt_num_value
        self.assertEqual(_fmt_num_value(700000.0), "700,000")
        self.assertEqual(_fmt_num_value(123.45), "123.45")
        self.assertEqual(_fmt_num_value(0), "")
        self.assertEqual(_fmt_num_value(None), "")

    def test_dates(self):
        from ui.field_inputs import _normalize_date_str, _validate_date_str
        self.assertTrue(_validate_date_str(" 2026-7-8 "))
        self.assertFalse(_validate_date_str("2026-02-30"))
        self.assertFalse(_validate_date_str(""))
        self.assertEqual(_normalize_date_str("2026-7-8"), "2026-07-08")
        self.assertEqual(_normalize_date_str(" x "), "x")

    def test_positive_number(self):
        from ui.field_inputs import _validate_positive_number
        for ok in ("1", "1,000", "12.5%", "0.01"):
            self.assertTrue(_validate_positive_number(ok), ok)
        for bad in ("", "0", "-1", "abc", "inf", "nan", "1e309"):
            self.assertFalse(_validate_positive_number(bad), bad)

    @pytest.mark.ui
    def test_edit_gets_commas_and_keeps_the_cursor_at_the_end(self):
        from ui.field_inputs import _fmt_num_edit
        e = QLineEdit()
        self.addCleanup(e.deleteLater)
        e.setText("1234567")
        e.setCursorPosition(7)
        _fmt_num_edit(e, e.text())
        self.assertEqual((e.text(), e.cursorPosition()), ("1,234,567", 9))
        e.setText("1234.50")
        _fmt_num_edit(e, e.text(), decimal=True)
        self.assertEqual(e.text(), "1,234.50")
        e.setText("abc")
        _fmt_num_edit(e, e.text())
        self.assertEqual(e.text(), "abc")                   # left as typed

    @pytest.mark.ui
    def test_validator_marks_and_clears_the_field(self):
        from ui.field_inputs import _mk_field_validator, _validate_positive_number
        e = QLineEdit()
        self.addCleanup(e.deleteLater)
        check = _mk_field_validator(e, _validate_positive_number, "양수를 입력")
        e.setText("-1")
        self.assertFalse(check())
        self.assertEqual(e.toolTip(), "양수를 입력")
        self.assertTrue(e.styleSheet())
        e.setText("3")
        self.assertTrue(check())
        self.assertEqual((e.toolTip(), e.styleSheet()), ("", ""))


class TestFinancialsLoadThread(unittest.TestCase):
    """run() is called on this thread: the signal is delivered at once."""

    def _run(self, **patch_kw):
        from threads.dart_threads import FinancialsLoadThread
        got = []
        t = FinancialsLoadThread("005930")
        self.addCleanup(t.deleteLater)
        t.finished_load.connect(lambda *a: got.append(a))
        with patch("data_fetcher.company_financials", **patch_kw):
            t.run()
        self.assertEqual(len(got), 1)
        return got[0]

    @pytest.mark.ui
    def test_the_data_and_the_ticker_come_back(self):
        self.assertEqual(self._run(return_value={"q": []}), ({"q": []}, "", "005930"))

    def test_a_missing_stock_is_none_without_an_error(self):
        self.assertEqual(self._run(return_value=None), (None, "", "005930"))

    def test_a_failure_is_reported_through_the_signal(self):
        data, error, ticker = self._run(side_effect=RuntimeError("db locked"))
        self.assertEqual((data, error, ticker), (None, "RuntimeError: db locked", "005930"))


if __name__ == "__main__":
    unittest.main()
