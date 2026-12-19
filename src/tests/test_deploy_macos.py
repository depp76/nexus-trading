"""tests/test_deploy_macos.py — deploy/macos (roadmap 4-1 step 1, 2026-12-17): the
LaunchDaemon plist template the install script fills in, and the scripts' own rules.

launchd itself cannot be run here (Windows, CI): this checks that the template renders to
a valid plist with what the daemon needs and that install.sh fills every placeholder."""
import plistlib
import re
import shutil
import subprocess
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
        self.assertLess(deploy.index("mv web/dist.new web/dist"), deploy.index('install.sh" restart'))   # restart last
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
