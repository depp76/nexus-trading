"""llm.client and llm.store (docs/dart_llm_plan.md 3-4): a fake Ollama -- a normal answer, a malformed
one, a timeout, an input past the context -- and the reuse of a stored answer. No real server is called."""
import json
import unittest

import requests

from llm import client as lc
from llm import store as ls

SCHEMA = {"type": "object", "properties": {"table": {"type": "integer", "minimum": -1},
                                           "names": {"type": "array", "items": {"type": "string"}}},
          "required": ["table", "names"], "additionalProperties": False}
MESSAGES = [{"role": "user", "content": "where is the table?"}]


class _Resp:
    def __init__(self, body, status=200):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class FakeSession:
    """Answers each post with the next item of `script`: a dict (Ollama's reply), an int status, or an
    exception to raise."""

    def __init__(self, *script):
        self.script = list(script)
        self.posts = []

    def post(self, url, json=None, timeout=None, allow_redirects=True):
        self.posts.append((url, json, timeout))
        self.redirects = allow_redirects
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, int):
            return _Resp({"error": "boom"}, item)
        if isinstance(item, list):
            return _Resp(item)
        return _Resp(item)

    def get(self, url, timeout=None, allow_redirects=True):
        self.redirects = allow_redirects
        if url.endswith("/api/tags"):
            return _Resp({"models": [{"name": "qwen4:35b-a3b"}]})
        if url.endswith("/api/ps"):
            return _Resp({"models": [{"name": "qwen4:35b-a3b", "size": 36e9, "size_vram": 36e9}]})
        return _Resp({"version": "0.9.0"})


def ollama(content, prompt=1200, out=40, ns=2_500_000_000):
    return {"model": "qwen4:35b-a3b", "message": {"role": "assistant", "content": content},
            "prompt_eval_count": prompt, "eval_count": out, "total_duration": ns, "done": True}


def make(*script, **settings):
    s = lc.Settings(**{"url": "http://127.0.0.1:11434", "model": "qwen4:35b-a3b", "num_ctx": 16384,
                       "timeout_s": 300.0, **settings})
    return lc.OllamaClient(s, session=FakeSession(*script))


class TestChat(unittest.TestCase):
    def test_a_normal_answer(self):
        c = make(ollama('{"table": 2, "names": ["DX", "DS"]}'))
        reply = c.chat(MESSAGES, SCHEMA)
        self.assertEqual(reply.data, {"table": 2, "names": ["DX", "DS"]})
        self.assertEqual((reply.prompt_tokens, reply.response_tokens), (1200, 40))
        self.assertAlmostEqual(reply.seconds, 2.5)
        url, body, timeout = c.session.posts[0]
        self.assertEqual(url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(body["options"], {"num_ctx": 16384, "temperature": 0, "num_predict": 4096})
        self.assertEqual(body["format"], SCHEMA)
        self.assertIs(body["stream"], False)
        self.assertIs(body["think"], False)            # no reasoning before a JSON answer (2026-12-19 pilot)
        self.assertEqual(timeout, 300.0)
        c = make(ollama('{"table": 2, "names": []}'), think=None)
        c.chat(MESSAGES, SCHEMA)
        self.assertNotIn("think", c.session.posts[0][1])

    def test_an_answer_that_is_not_json_or_does_not_fit_is_invalid(self):
        for content in ("table 2", '{"table": "2", "names": []}', '{"table": 2}', '{"table": 2, "names": [], "x": 1}',
                        '{"table": -5, "names": []}'):
            with self.subTest(content=content):
                with self.assertRaises(lc.LlmInvalid) as cm:
                    make(ollama(content)).chat(MESSAGES, SCHEMA)
                self.assertEqual(cm.exception.raw, content)
                self.assertEqual(cm.exception.prompt_tokens, 1200)

    def test_a_timeout_is_tried_once_more(self):
        c = make(requests.Timeout("slow"), ollama('{"table": 0, "names": []}'))
        self.assertEqual(c.chat(MESSAGES, SCHEMA).data["table"], 0)
        self.assertEqual(len(c.session.posts), 2)

    def test_two_timeouts_are_no_answer(self):
        c = make(requests.Timeout("slow"), requests.ConnectionError("down"))
        with self.assertRaises(lc.LlmUnavailable):
            c.chat(MESSAGES, SCHEMA)
        self.assertEqual(len(c.session.posts), 2)

    def test_an_error_status_is_no_answer_without_a_retry(self):
        c = make(404)
        with self.assertRaises(lc.LlmUnavailable):
            c.chat(MESSAGES, SCHEMA)
        self.assertEqual(len(c.session.posts), 1)

    def test_an_input_past_90_percent_of_the_context_is_refused(self):
        # Ollama counted more than 0.9 x num_ctx: the answer is not used, whatever it says.
        c = make(ollama('{"table": 1, "names": []}', prompt=15_000))
        with self.assertRaises(lc.LlmContextExceeded) as cm:
            c.chat(MESSAGES, SCHEMA)
        self.assertEqual(cm.exception.prompt_tokens, 15_000)
        # Even a low estimate does not fit: refused before any call.
        c = make()
        with self.assertRaises(lc.LlmContextExceeded):
            c.chat([{"role": "user", "content": "가" * 40_000}], SCHEMA)
        self.assertEqual(c.session.posts, [])

    def test_only_a_loopback_url(self):
        for url in ("http://192.168.0.5:11434", "http://mac-mini.tail0c734f.ts.net:11434", "ftp://127.0.0.1"):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    lc.check_loopback(url)
        self.assertEqual(lc.check_loopback("http://localhost:11434/"), "http://localhost:11434")

    def test_settings_from_the_environment(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"NEXUS_LLM_MODEL": "qwen3.8:27b-mlx", "NEXUS_LLM_CTX": "8192"}):
            s = lc.Settings.from_env()
        self.assertEqual((s.url, s.model, s.num_ctx, s.timeout_s), (lc.DEFAULT_URL, "qwen3.8:27b-mlx", 8192, 300.0))
        with patch.dict(os.environ, {"NEXUS_LLM_URL": "http://10.0.0.2:11434"}):
            with self.assertRaises(ValueError):
                lc.Settings.from_env()
        self.assertEqual(lc.Settings.from_env(model="x").model, "x")
        for raw, want in (("", False), ("true", True), ("off", False), ("default", None)):
            with patch.dict(os.environ, {"NEXUS_LLM_THINK": raw}):
                self.assertIs(lc.Settings.from_env().think, want)
        with patch.dict(os.environ, {"NEXUS_LLM_THINK": "maybe"}):
            with self.assertRaises(ValueError):
                lc.Settings.from_env()

    def test_models_and_loaded(self):
        c = make()
        self.assertEqual(c.version(), "0.9.0")
        self.assertEqual(c.models(), ["qwen4:35b-a3b"])
        self.assertEqual(c.loaded()[0]["name"], "qwen4:35b-a3b")


class TestReview20261219(unittest.TestCase):
    """code review/codex.md and gemini.md, 2026-12-19."""

    def test_no_proxy_and_no_redirect(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"HTTP_PROXY": "http://proxy.example:3128", "NO_PROXY": ""}):
            c = lc.OllamaClient(lc.Settings())
        self.assertIs(c.session.trust_env, False)          # the environment's proxy is never used
        c.close()
        for status in (307, 308, 301):
            with self.subTest(status=status):
                fake = make(status)
                with self.assertRaises(lc.LlmUnavailable):
                    fake.chat(MESSAGES, SCHEMA)
                self.assertIs(fake.session.redirects, False)
                self.assertEqual(len(fake.session.posts), 1)

    def test_a_malformed_reply_is_an_error_not_a_crash(self):
        bad = ([], {"message": {"content": {"table": 1}}}, {"message": "text"}, {"no": "message"})
        for body in bad:
            with self.subTest(body=body):
                c = make()
                c.session.script.append(body)
                with self.assertRaises(lc.LlmError):
                    c.chat(MESSAGES, SCHEMA)
        reply = make(dict(ollama('{"table": 1, "names": []}'), prompt_eval_count="many", eval_count=None,
                          total_duration="x")).chat(MESSAGES, SCHEMA)
        self.assertEqual((reply.prompt_tokens, reply.response_tokens), (None, None))

    def test_a_malformed_reply_is_recorded_and_the_next_one_is_read(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            store = ls.LlmStore(f"{d}/llm.db")
            c = make([], ollama('{"table": 0, "names": []}'))
            self.assertEqual(ls.extract(store, c, _Task, MESSAGES).outcome, "error")
            self.assertEqual(ls.extract(store, c, _Task, [{"role": "user", "content": "next"}]).outcome, "ok")
            store.close()

    def test_settings_are_checked_however_made(self):
        self.assertEqual(lc.Settings(url="http://127.0.0.1:11434/").url, "http://127.0.0.1:11434")
        c = make(ollama('{"table": 0, "names": []}'), url="http://127.0.0.1:11434/")
        c.chat(MESSAGES, SCHEMA)
        self.assertEqual(c.session.posts[0][0], "http://127.0.0.1:11434/api/chat")
        for bad in ({"num_ctx": 0}, {"timeout_s": -1}, {"url": "http://10.1.1.1:11434"}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    lc.Settings(**bad)
        with self.assertRaises(ValueError):
            lc.Settings.from_env(num_ctx=0)
        with self.assertRaises(ValueError):
            make().chat(MESSAGES, SCHEMA, num_ctx=0)

    def test_close_closes_only_its_own_session(self):
        from unittest.mock import MagicMock
        given = MagicMock()
        with lc.OllamaClient(lc.Settings(), session=given):
            pass
        given.close.assert_not_called()
        with lc.OllamaClient(lc.Settings()) as own:
            own.session = MagicMock(wraps=own.session)
        own.session.close.assert_called_once()


class _Task:
    TASK, TASK_VERSION, SCHEMA = "segment_locate", 1, SCHEMA


class TestStore(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.store = ls.LlmStore(f"{self.dir.name}/llm.db")

    def tearDown(self):
        self.store.close()
        self.dir.cleanup()

    def test_the_same_input_is_not_asked_again(self):
        c = make(ollama('{"table": 3, "names": ["A"]}'))
        meta = {"rcept_no": "20251114000123", "corp_code": "00126380", "fiscal_year": 2025, "fiscal_q": 3}
        first = ls.extract(self.store, c, _Task, MESSAGES, meta)
        second = ls.extract(self.store, c, _Task, MESSAGES, meta)
        self.assertEqual((first.outcome, first.cached, first.data), ("ok", False, {"table": 3, "names": ["A"]}))
        self.assertEqual((second.outcome, second.cached, second.data), ("ok", True, {"table": 3, "names": ["A"]}))
        self.assertEqual(len(c.session.posts), 1)
        row = self.store.conn.execute("SELECT * FROM llm_extract").fetchone()
        self.assertEqual((row["task"], row["task_version"], row["model"], row["rcept_no"], row["fiscal_q"],
                          row["request_tokens"], row["response_tokens"]),
                         ("segment_locate", 1, "qwen4:35b-a3b", "20251114000123", 3, 1200, 40))

    def test_another_model_or_version_or_input_is_asked(self):
        c = make(*(ollama('{"table": 1, "names": []}') for _ in range(3)))
        ls.extract(self.store, c, _Task, MESSAGES)
        c.settings = lc.Settings(model="qwen3.8:27b-mlx")
        ls.extract(self.store, c, _Task, MESSAGES)
        ls.extract(self.store, c, _Task, [{"role": "user", "content": "another"}])
        self.assertEqual(len(c.session.posts), 3)

        class V2(_Task):
            TASK_VERSION = 2
        c.session.script.append(ollama('{"table": 1, "names": []}'))
        ls.extract(self.store, c, V2, MESSAGES)
        self.assertEqual(len(c.session.posts), 4)

    def test_thinking_or_not_is_another_input(self):
        c = make(ollama('{"table": 1, "names": []}'), ollama('{"table": 1, "names": []}'))
        ls.extract(self.store, c, _Task, MESSAGES)
        c.settings = lc.Settings(think=True)
        self.assertFalse(ls.extract(self.store, c, _Task, MESSAGES).cached)
        self.assertEqual(len(c.session.posts), 2)

    def test_a_failed_call_is_asked_again_and_an_invalid_answer_is_kept(self):
        c = make(requests.Timeout("a"), requests.Timeout("b"), ollama('{"table": 0, "names": []}'))
        failed = ls.extract(self.store, c, _Task, MESSAGES)
        self.assertEqual(failed.outcome, "error")
        again = ls.extract(self.store, c, _Task, MESSAGES)
        self.assertEqual((again.outcome, again.cached), ("ok", False))
        self.assertEqual(self.store.conn.execute("SELECT COUNT(*) FROM llm_extract").fetchone()[0], 1)

        c2 = make(ollama("not json"))
        bad = ls.extract(self.store, c2, _Task, [{"role": "user", "content": "x"}])
        self.assertEqual(bad.outcome, "invalid")
        self.assertEqual(ls.extract(self.store, c2, _Task, [{"role": "user", "content": "x"}]).cached, True)
        self.assertEqual(len(c2.session.posts), 1)

    def test_a_context_overflow_is_an_error_kept_for_a_retry(self):
        c = make(ollama('{"table": 1, "names": []}', prompt=16_000))
        got = ls.extract(self.store, c, _Task, MESSAGES)
        self.assertEqual(got.outcome, "error")
        self.assertIn("context", self.store.conn.execute("SELECT output_json FROM llm_extract").fetchone()[0])

    def test_the_checks_verdict(self):
        c = make(ollama('{"table": 1, "names": []}'))
        got = ls.extract(self.store, c, _Task, MESSAGES)
        self.store.set_outcome(got.id, "rejected")
        again = ls.extract(self.store, c, _Task, MESSAGES)
        self.assertEqual((again.outcome, again.cached, again.data), ("rejected", True, {"table": 1, "names": []}))
        with self.assertRaises(ValueError):
            self.store.set_outcome(got.id, "error")

    def test_the_input_hash_is_canonical(self):
        self.assertEqual(ls.input_hash({"a": 1, "b": [1, 2]}), ls.input_hash({"b": [1, 2], "a": 1}))
        self.assertNotEqual(ls.input_hash({"a": 1}), ls.input_hash({"a": 2}))


if __name__ == "__main__":
    unittest.main()
