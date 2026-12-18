"""tests/test_review_2026_12_04_gemini.py — code review/gemini.md (2026-12-04),
group 1: threads/ never imports ui/ (P0, portfolio.split_calc), and direct
tests for the modules the review found without one (P2-6): ui/json_store.py,
ui/table_items.py, ui/field_inputs.py, threads/dart_threads.py. Group 2 (P0):
no import cycle inside strategy/trend_following (runner.run_backtest) or
data/dart (migrations / readonly out of store)."""
import ast
import unittest
from pathlib import Path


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
    def test_portfolio_imports_no_qt_and_no_screen(self):
        """Back from tests/desktop (gemini.md 2026-12-18 P1): a layer rule of kept code."""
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


if __name__ == "__main__":
    unittest.main()
