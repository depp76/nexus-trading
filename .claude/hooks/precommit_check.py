"""Pre-commit checks: run ruff and pytest (and the web's typecheck and tests) before a commit.

Two entry points share the same checks:

* Claude Code PreToolUse hook (no arguments): reads the hook payload (JSON) on stdin.
  For a Bash/PowerShell command that contains `git commit`, it runs the checks and
  exits 2 (blocking the tool call, stderr goes back to Claude) when either fails.
  When the git hook below is installed it does nothing, so the checks run once.
* git pre-commit hook (`--git`, called by `.githooks/pre-commit`): runs the checks for
  every commit, including ones made outside Claude, and exits 1 to abort the commit.
  Installed with `git config core.hooksPath .githooks`.

Commits that touch nothing under src/ or the requirements files skip ruff and pytest; the
web's `npm run typecheck` and `npm test` run when one touches web/ (its build output and
node_modules aside; desktop removal stage A, 2026-12-18). The checks run against the working
tree, not only the staged content.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The repo's venv: Scripts/*.exe on Windows, bin/* on macOS / Linux (the Mac mini server).
_VENV_BIN, _EXE = (("Scripts", ".exe") if os.name == "nt" else ("bin", ""))
PY = ROOT / ".venv" / _VENV_BIN / f"python{_EXE}"
RUFF = ROOT / ".venv" / _VENV_BIN / f"ruff{_EXE}"
COMMIT_RE = re.compile(r"\bgit\b(?:\s+-\S+(?:\s+\S+)?)*\s+commit(?![-\w])")
TAIL_LINES = 40


def _git_lines(args: list[str]) -> list[str]:
    res = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def _changed_paths() -> list[str]:
    """Paths changed against HEAD (staged or not) plus untracked files."""
    return (_git_lines(["diff", "HEAD", "--name-only"])
            + _git_lines(["ls-files", "--others", "--exclude-standard"]))


def _staged_paths() -> list[str]:
    return _git_lines(["diff", "--cached", "--name-only"])


def _git_hook_installed() -> bool:
    hooks_path = _git_lines(["config", "--get", "core.hooksPath"])
    return (bool(hooks_path) and hooks_path[0].replace("\\", "/").rstrip("/") == ".githooks"
            and (ROOT / ".githooks" / "pre-commit").is_file())


def _needs_checks(paths: list[str]) -> bool:
    return any(p.startswith(("src/", "requirements")) for p in paths)


def _needs_web_checks(paths: list[str]) -> bool:
    return any(p.startswith("web/") and not p.startswith(("web/dist/", "web/node_modules/")) for p in paths)


def _run(label: str, cmd: list[str], cwd: Path = ROOT) -> str | None:
    """Run one check; return an error report or None when it passed."""
    # Qt tests draw offscreen (no windows on the desktop during a commit).
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    res = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                         encoding="utf-8", errors="replace", env=env)
    if res.returncode == 0:
        return None
    lines = (res.stdout + res.stderr).strip().splitlines()
    return f"[{label}] failed (exit {res.returncode}):\n" + "\n".join(lines[-TAIL_LINES:])


def _run_checks() -> list[str]:
    return [e for e in (
        _run("ruff", [str(RUFF), "check", "src"]),
        _run("pytest", [str(PY), "-m", "pytest", "src/tests", "-q", "-p", "no:cacheprovider"]),
    ) if e]


def _run_web_checks() -> list[str]:
    """`npm run typecheck` and `npm test` in web/ (TESTING.md 1)."""
    npm = shutil.which("npm")                  # npm.cmd on Windows
    if npm is None:
        return ["[web] npm not found on PATH: the web checks could not run"]
    web = ROOT / "web"
    if not (web / "node_modules").is_dir():
        return ["[web] web/node_modules is missing: run `npm ci` in web/ first"]
    return [e for e in (
        _run("web typecheck", [npm, "run", "typecheck"], cwd=web),
        _run("web test", [npm, "test"], cwd=web),
    ) if e]


def _check_names(paths: list[str]) -> list[str]:
    """The checks the changed `paths` call for."""
    return ((["ruff + pytest"] if _needs_checks(paths) else [])
            + (["web typecheck + test"] if _needs_web_checks(paths) else []))


def _checks_for(paths: list[str]) -> list[str]:
    """Run the checks `paths` call for; their error reports."""
    return ((_run_checks() if _needs_checks(paths) else [])
            + (_run_web_checks() if _needs_web_checks(paths) else []))


def git_main() -> int:
    """Entry point for the git pre-commit hook."""
    paths = _staged_paths()
    names = _check_names(paths)
    if not names:
        return 0
    print(f"pre-commit: {', '.join(names)} ...", file=sys.stderr)
    errors = _checks_for(paths)
    if errors:
        print("Pre-commit checks failed; the commit was aborted "
              "(git commit --no-verify skips this).\n\n" + "\n\n".join(errors),
              file=sys.stderr)
        return 1
    return 0


def main() -> int:
    if _git_hook_installed():
        return 0
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not COMMIT_RE.search(command):
        return 0
    paths = _changed_paths()
    if not _check_names(paths):
        return 0
    errors = _checks_for(paths)
    if errors:
        print("Pre-commit checks failed; the commit was blocked. Fix the code "
              "(change a test only when its expected value legitimately changed) "
              "and commit again.\n\n" + "\n\n".join(errors), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(git_main() if "--git" in sys.argv[1:] else main())
