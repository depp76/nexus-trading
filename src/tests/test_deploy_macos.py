"""tests/test_deploy_macos.py — deploy/macos (roadmap 4-1 step 1, 2026-12-17): the
LaunchDaemon plist template the install script fills in, and the scripts' own rules.

launchd itself cannot be run here (Windows, CI): this checks that the template renders to
a valid plist with what the daemon needs and that install.sh fills every placeholder."""
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DEPLOY = REPO / "deploy" / "macos"
LABEL = "com.nexus-trading.server"
TEMPLATE = DEPLOY / f"{LABEL}.plist.template"
PLACEHOLDER = re.compile(r"@([A-Z_]+)@")
FAKE = {"LABEL": LABEL, "USER": "jane", "HOME": "/Users/jane", "REPO": "/Users/jane/nexus/prod",
        "LOG_DIR": "/Users/jane/nexus/logs"}


def _render(values=FAKE) -> bytes:
    """What install.sh's sed does: every @NAME@ replaced by its value."""
    text = TEMPLATE.read_text(encoding="utf-8")
    for name, value in values.items():
        text = text.replace(f"@{name}@", value)
    return text.encode("utf-8")


class TestPlistTemplate(unittest.TestCase):
    def test_it_renders_to_a_valid_plist_with_no_placeholder_left(self):
        rendered = _render()
        self.assertEqual(PLACEHOLDER.findall(rendered.decode("utf-8")), [])
        plist = plistlib.loads(rendered)
        self.assertIsInstance(plist, dict)

    def test_the_daemon_runs_the_server_as_the_user_from_src(self):
        plist = plistlib.loads(_render())
        self.assertEqual(plist["Label"], LABEL)
        self.assertEqual(plist["UserName"], "jane")                    # not root
        self.assertEqual(plist["WorkingDirectory"], "/Users/jane/nexus/prod/src")
        self.assertEqual(plist["ProgramArguments"], ["/Users/jane/nexus/prod/.venv/bin/python", "-m", "server"])

    def test_it_starts_at_boot_and_comes_back_without_spinning(self):
        plist = plistlib.loads(_render())
        self.assertIs(plist["RunAtLoad"], True)
        self.assertIs(plist["KeepAlive"], True)
        self.assertGreaterEqual(plist["ThrottleInterval"], 10)
        self.assertLessEqual(plist["ThrottleInterval"], 120)
        self.assertGreaterEqual(plist["ExitTimeOut"], 10)              # time for a clean SIGTERM stop

    def test_environment_and_logs(self):
        plist = plistlib.loads(_render())
        env = plist["EnvironmentVariables"]
        self.assertEqual((env["HOME"], env["USER"], env["LOGNAME"]), ("/Users/jane", "jane", "jane"))
        self.assertIn("/usr/bin", env["PATH"].split(":"))
        self.assertIn("/opt/homebrew/bin", env["PATH"].split(":"))
        self.assertTrue(env["LANG"].endswith("UTF-8"))
        self.assertEqual(plist["StandardOutPath"], "/Users/jane/nexus/logs/server.stdout.log")
        self.assertEqual(plist["StandardErrorPath"], "/Users/jane/nexus/logs/server.stderr.log")
        self.assertEqual(plist["Umask"], 0o077)

    def test_no_secret_or_setting_of_the_app_is_in_the_plist(self):
        """.env stays the one place for them (the server loads it itself)."""
        text = _render().decode("utf-8")
        for name in ("NEXUS_WEB_PASSWORD", "NEXUS_WEB_SECRET", "KRX_AUTH_KEY", "GOOGLE_API_KEY", "DART_API_KEY"):
            self.assertNotIn(name, text)
        self.assertEqual([k for k in plistlib.loads(_render())["EnvironmentVariables"] if k.startswith("NEXUS_")], [])

    def test_a_path_with_a_space_still_renders(self):
        plist = plistlib.loads(_render(dict(FAKE, REPO="/Users/jane/My Projects/nexus")))
        self.assertEqual(plist["ProgramArguments"][0], "/Users/jane/My Projects/nexus/.venv/bin/python")


class TestScripts(unittest.TestCase):
    SCRIPTS = ("install.sh", "deploy.sh")

    def test_install_fills_every_placeholder_of_the_template(self):
        used = set(PLACEHOLDER.findall(TEMPLATE.read_text(encoding="utf-8")))
        self.assertEqual(used, set(FAKE))
        script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
        filled = set(re.findall(r's\|@([A-Z_]+)@\|', script))
        self.assertEqual(filled, used)

    def test_the_label_is_one_name_everywhere(self):
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                self.assertIn(f'LABEL="{LABEL}"', (DEPLOY / name).read_text(encoding="utf-8"))

    def test_sh_set_eu_and_unix_line_endings(self):
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                raw = (DEPLOY / name).read_bytes()
                self.assertTrue(raw.startswith(b"#!/bin/sh\n"))
                self.assertNotIn(b"\r", raw)
                self.assertRegex(raw.decode("utf-8"), r"(?m)^set -eu$")
        self.assertNotIn(b"\r", TEMPLATE.read_bytes())

    def test_install_uses_the_system_domain_and_deploy_restarts_it(self):
        install = (DEPLOY / "install.sh").read_text(encoding="utf-8")
        deploy = (DEPLOY / "deploy.sh").read_text(encoding="utf-8")
        self.assertIn("launchctl bootstrap system", install)
        self.assertIn("launchctl bootout", install)
        self.assertIn("/Library/LaunchDaemons/", install)
        self.assertIn("plutil -lint", install)
        # Since 2026-12-18 (code review/codex.md): the page is built aside (web/dist.new) and put in
        # place after the tests, and the restart is install.sh restart, which waits for the new
        # process to answer -- deploy.sh no longer calls launchctl itself.
        for step in ("git pull --ff-only", "pip install", "-r requirements.txt", "npm ci && npm run build",
                     "--outDir dist.new", 'install.sh" restart'):
            self.assertIn(step, deploy)
        self.assertNotIn("launchctl kickstart", deploy)
        self.assertLess(deploy.index("npm ci"), deploy.index("mv web/dist.new web/dist"))
        self.assertLess(deploy.index("pytest src/tests"), deploy.index("mv web/dist.new web/dist"))
        steps = deploy[deploy.index("trap roll_back EXIT"):]                     # roll_back above it restarts too
        self.assertLess(steps.index("mv web/dist.new web/dist"), steps.index('install.sh" restart'))   # restart last
        self.assertIn("launchctl kickstart -k", install)
        self.assertLess(install.index("old=$(service_pid)"), install.index("wait_health || {"))
        plist = (DEPLOY / "com.nexus-trading.server.plist.template").read_text(encoding="utf-8")
        self.assertIn("<key>TZ</key>", plist)
        self.assertIn("<string>Asia/Seoul</string>", plist)

    def test_the_scripts_parse(self):
        """`sh -n` where a POSIX shell is on PATH (the Mac, Git Bash, CI); the rules above
        are checked everywhere."""
        sh = shutil.which("sh")
        if sh is None:
            return
        for name in self.SCRIPTS:
            with self.subTest(script=name):
                done = subprocess.run([sh, "-n", str(DEPLOY / name)], capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stderr), (0, ""))



def _sh() -> str | None:
    """A POSIX shell: on PATH, else the one that comes with Git for Windows."""
    found = shutil.which("sh")
    git = shutil.which("git")
    if found is None and git:
        aside = Path(git).resolve().parents[1] / "bin" / "sh.exe"
        found = str(aside) if aside.is_file() else None
    return found


@unittest.skipIf(_sh() is None or shutil.which("git") is None, "needs sh and git")
class TestDeployRollback(unittest.TestCase):
    """deploy.sh run for real in a throwaway checkout, with a made-up npm, python, launchctl and install.sh
    (code review/codex.md 2026-12-22 R07): a failed step leaves the version it started from."""

    FAKES = {
        "bin/launchctl": '[ -z "${NOT_INSTALLED:-}" ]',
        "bin/npm": 'echo "npm $1" >> "$LOG"\n[ "$1" = run ] || exit 0\n'
                   'case " $FAIL " in *" build "*) exit 7;; *" empty-build "*) exit 0;; esac\n'
                   'mkdir dist.new && cp ../version dist.new/index.html',
        "python": 'case "$2" in\n'
                  'pip) echo "pip $(cat requirements.txt)" >> "$LOG"; case " $FAIL " in *" pip-$(cat requirements.txt) "*) exit 8;; esac;;\n'
                  'pytest) echo pytest >> "$LOG"; case " $FAIL " in *" pytest "*) exit 9;; *" stopped "*) kill -TERM $PPID;; esac;;\nesac',
        "install.sh": 'echo "restart $(cat version) page $(cat web/dist/index.html)" >> "$LOG"\n'
                      'case " $FAIL " in *" restart-$(cat version) "*) exit 5;; esac',
    }

    @classmethod
    def setUpClass(cls):
        """The repositories, made once: each test works in its own copy of the checkout."""
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.made = Path(tmp.name).resolve()
        # No GIT_* of ours: inside the pre-commit hook they name the real repository.
        cls.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        (cls.made / "gitconfig").write_text("[user]\nname = t\nemail = t@example.invalid\n[init]\ndefaultBranch = master\n")
        cls.env.update(GIT_CONFIG_GLOBAL=str(cls.made / "gitconfig"), GIT_CONFIG_NOSYSTEM="1", FAIL="")
        origin = cls.made / "origin"
        cls._write(origin / "deploy/macos/deploy.sh", (DEPLOY / "deploy.sh").read_text(encoding="utf-8"))
        cls._write(origin / "deploy/macos/install.sh", "#!/bin/sh\n" + cls.FAKES["install.sh"] + "\n")
        cls._write(origin / ".gitignore", ".venv/\nweb/dist/\nweb/dist.*/\n")
        cls._write(origin / "web/package.json", "{}\n")
        cls._git(cls.made, "init", "-q", "origin")
        cls.old = cls._release(origin, "old")
        cls._git(cls.made, "clone", "-q", str(origin), "prod")
        cls.new = cls._release(origin, "new")
        cls._write(cls.made / "prod/.venv/bin/python", "#!/bin/sh\n" + cls.FAKES["python"] + "\n")
        cls._write(cls.made / "prod/web/dist/index.html", "old\n")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo, self.log = self.tmp / "prod", self.tmp / "log"
        shutil.copytree(self.made / "prod", self.repo)
        for name in ("launchctl", "npm"):
            self._write(self.tmp / "bin" / name, "#!/bin/sh\n" + self.FAKES[f"bin/{name}"] + "\n")
        self.env = {**type(self).env, "LOG": self.log.as_posix(), "GIT_CEILING_DIRECTORIES": str(self.tmp),
                    "PATH": str(self.tmp / "bin") + os.pathsep + type(self).env["PATH"]}

    @staticmethod
    def _write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o755)

    @classmethod
    def _git(cls, folder: Path, *args) -> str:
        return subprocess.run(["git", *args], cwd=folder, env=cls.env, check=True, capture_output=True,
                              text=True).stdout.strip()

    @classmethod
    def _release(cls, origin: Path, name: str) -> str:
        cls._write(origin / "version", name + "\n")
        cls._write(origin / "requirements.txt", name + "\n")
        cls._git(origin, "add", "-A")
        cls._git(origin, "commit", "-q", "-m", name)
        return cls._git(origin, "rev-parse", "HEAD")

    def _deploy(self, *args, fail="", **env):
        done = subprocess.run([_sh(), "deploy/macos/deploy.sh", *args], cwd=self.repo, env={**self.env, "FAIL": fail, **env},
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        self.said = done.stdout + done.stderr
        steps = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        return done.returncode, [s for s in steps if not s.startswith("npm")]

    def _is(self, commit: str, page: str) -> None:
        self.assertEqual(self._git(self.repo, "rev-parse", "HEAD"), commit, self.said)
        self.assertEqual((self.repo / "web/dist/index.html").read_text().strip(), page, self.said)

    def test_a_good_release_is_deployed(self):
        self.assertEqual(self._deploy("--test"), (0, ["pip new", "pytest", "restart new page new"]), self.said)
        self._is(self.new, "new")
        self.assertFalse((self.repo / "web/dist.old").exists())

    def test_a_server_that_does_not_answer_brings_the_old_version_back(self):
        self.assertEqual(self._deploy(fail="restart-new"),
                         (5, ["pip new", "restart new page new", "pip old", "restart old page old"]), self.said)
        self._is(self.old, "old")
        self.assertIn("NOT deployed", self.said)
        self.assertEqual(self._git(self.repo, "status", "--porcelain"), "")
        self.log.unlink()                                      # and the next release goes through
        self.assertEqual(self._deploy()[0], 0, self.said)
        self._is(self.new, "new")

    def test_a_step_before_the_restart_goes_back_without_one(self):
        for fail, code in (("pip-new", 8), ("build", 7), ("pytest", 9), ("stopped", 130), ("empty-build", None)):
            with self.subTest(fail=fail):
                self.log.unlink(missing_ok=True)
                got, steps = self._deploy("--test", fail=fail)
                self.assertTrue(got == code if code else got != 0, self.said)
                self.assertEqual(steps[-1], "pip old")
                self.assertFalse([s for s in steps if s.startswith("restart")])
                self._is(self.old, "old")

    def test_an_old_version_that_fails_too_is_said(self):
        code, steps = self._deploy(fail="restart-new restart-old pip-old")
        self.assertEqual((code, steps[-1]), (5, "restart old page old"))
        self._is(self.old, "old")
        self.assertIn("does not answer", self.said)
        self.assertIn("the old requirements could not be installed", self.said)
        self.assertNotIn("NOT deployed", self.said)

    def test_a_file_edited_by_hand_is_never_overwritten(self):
        # Edited while the deploy ran: git pull itself refuses one edited before.
        self._write(self.tmp / "bin/npm", "#!/bin/sh\necho mine > ../requirements.txt\n" + self.FAKES["bin/npm"] + "\n")
        self.assertEqual(self._deploy(fail="restart-new")[0], 5)
        self.assertEqual((self.repo / "requirements.txt").read_text().strip(), "mine")
        self._is(self.new, "new")                               # source and page still belong together
        for step in (f"git reset --keep {self.old}", "pip install -r requirements.txt", "mv web/dist.old web/dist",
                     "install.sh restart"):
            self.assertIn(step, self.said)
        self.assertEqual((self.repo / "web/dist.old/index.html").read_text().strip(), "old")

    def test_with_no_new_commit_there_is_nothing_to_go_back_to(self):
        self.assertEqual(self._deploy()[0], 0, self.said)
        self.log.unlink()
        self.assertEqual(self._deploy(fail="restart-new"), (5, ["pip new", "restart new page new"]))
        self._is(self.new, "new")
        self.assertIn("no older version", self.said)

    def test_not_installed_is_built_and_kept(self):
        self.assertEqual(self._deploy(NOT_INSTALLED="1"), (2, ["pip new"]), self.said)
        self._is(self.new, "new")

    def test_a_page_left_aside_by_a_killed_run_is_put_back(self):
        (self.repo / "web/dist").rename(self.repo / "web/dist.old")
        self.assertEqual(self._deploy(fail="build")[0], 7)
        self._is(self.old, "old")


LLM_LABEL = "com.nexus-trading.llm"
LLM_TEMPLATE = DEPLOY / f"{LLM_LABEL}.plist.template"
LLM_FAKE = {"LABEL": LLM_LABEL, "USER": "jane", "HOME": "/Users/jane", "LOG_DIR": "/Users/jane/source-code/nexus/logs"}


class TestLlmPlist(unittest.TestCase):
    """The local LLM's daemon (docs/dart_llm_plan.md 3): Ollama on the loopback, at boot, as the user."""

    def _plist(self) -> dict:
        text = LLM_TEMPLATE.read_text(encoding="utf-8")
        for name, value in LLM_FAKE.items():
            text = text.replace(f"@{name}@", value)
        self.assertIsNone(PLACEHOLDER.search(text))
        return plistlib.loads(text.encode("utf-8"))

    def test_it_runs_ollama_on_the_loopback_only(self):
        p = self._plist()
        self.assertEqual(p["Label"], LLM_LABEL)
        self.assertEqual(p["UserName"], "jane")
        self.assertEqual(p["ProgramArguments"], ["/opt/homebrew/bin/ollama", "serve"])
        env = p["EnvironmentVariables"]
        self.assertEqual(env["OLLAMA_HOST"], "127.0.0.1:11434")
        self.assertEqual((env["OLLAMA_MAX_LOADED_MODELS"], env["OLLAMA_NUM_PARALLEL"], env["OLLAMA_KEEP_ALIVE"]),
                         ("1", "1", "10m"))
        self.assertEqual(env["HOME"], "/Users/jane")
        self.assertNotIn("OLLAMA_ORIGINS", env)
        self.assertNotIn("0.0.0.0", LLM_TEMPLATE.read_text(encoding="utf-8"))

    def test_it_starts_at_boot_comes_back_and_logs(self):
        p = self._plist()
        self.assertIs(p["RunAtLoad"], True)
        self.assertIs(p["KeepAlive"], True)
        self.assertGreaterEqual(p["ThrottleInterval"], 10)
        self.assertEqual(p["StandardOutPath"], "/Users/jane/source-code/nexus/logs/llm.log")
        self.assertNotIn(b"\r", LLM_TEMPLATE.read_bytes())

    def test_install_has_the_llm_commands_and_fills_its_placeholders(self):
        script = (DEPLOY / "install.sh").read_text(encoding="utf-8")
        self.assertIn(f'LLM_LABEL="{LLM_LABEL}"', script)
        self.assertEqual(set(PLACEHOLDER.findall(LLM_TEMPLATE.read_text(encoding="utf-8"))), set(LLM_FAKE))
        llm_render = script[script.index("llm_render() {"):script.index("llm_loaded()")]
        self.assertEqual(set(re.findall(r's\|@([A-Z_]+)@\|', llm_render)), set(LLM_FAKE))
        for command in ("llm-install)", "llm-uninstall)", "llm-status)", "llm-render)"):
            self.assertIn(command, script)
        # brew services' Ollama is reported and the install stops; it is never stopped by the script.
        install = script[script.index("llm_install() {"):script.index("llm_uninstall() {")]
        self.assertIn("brew services stop ollama", install)
        self.assertIn("exit 1", install)
        self.assertNotRegex(script, r'(?m)^\s*\$\{AS_USER\} "\$\{BREW\}" services stop')

    def test_the_readme_uses_the_source_code_folder(self):
        readme = (DEPLOY / "README.md").read_text(encoding="utf-8")
        self.assertNotRegex(readme, r"~/nexus\b")
        self.assertIn("llm-install", readme)


if __name__ == "__main__":
    unittest.main()
