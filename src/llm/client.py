"""Ollama /api/chat on the loopback (docs/dart_llm_plan.md 3).

Every request names the model, `options.num_ctx` (Ollama's default context is short and cuts the input
without a word) and `temperature` 0, and puts the task's JSON schema in `format`. The reply is parsed and
checked against that schema here; a reply that is not JSON or does not fit is `LlmInvalid`, never read.

An input that does not fit is refused, not read truncated: before the call when even a low estimate of
its tokens passes CTX_LIMIT_SHARE of num_ctx, after it when Ollama's own count (`prompt_eval_count`) does.

Settings (environment, else the repo's .env): NEXUS_LLM_URL (http://127.0.0.1:11434), NEXUS_LLM_MODEL
(qwen4:35b-a3b), NEXUS_LLM_CTX (16384), NEXUS_LLM_TIMEOUT_S (300). The URL must be a loopback one: the
Ollama server is never exposed and nothing here talks to another host.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import requests

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen4:35b-a3b"
DEFAULT_CTX = 16384
DEFAULT_TIMEOUT_S = 300.0
CTX_LIMIT_SHARE = 0.9        # an input past this share of num_ctx is refused (plan 3)
RETRIES = 1                  # one more try after a connection error or a timeout
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class LlmError(RuntimeError):
    """The LLM gave no usable answer. `prompt_tokens`, `response_tokens` and `seconds` are what is
    known of the call (None when it never reached the model)."""

    def __init__(self, message: str, *, prompt_tokens: int | None = None, response_tokens: int | None = None,
                 seconds: float | None = None, raw: str | None = None):
        super().__init__(message)
        self.prompt_tokens = prompt_tokens
        self.response_tokens = response_tokens
        self.seconds = seconds
        self.raw = raw


class LlmUnavailable(LlmError):
    """No answer: the server could not be reached, timed out (after the retry) or answered an error."""


class LlmInvalid(LlmError):
    """An answer that is not JSON or does not fit the task's schema (`raw` is the text)."""


class LlmContextExceeded(LlmError):
    """The input does not fit CTX_LIMIT_SHARE of the context: a truncated input is never read."""


def check_loopback(url: str) -> str:
    """`url` without a trailing slash; ValueError unless it is an http(s) URL on the loopback."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or (parts.hostname or "") not in _LOOPBACK:
        raise ValueError(f"the LLM URL must be a loopback http URL (127.0.0.1), not {url!r}")
    return url.rstrip("/")


def _env(name: str) -> str:
    """`name` from the environment, else from the repo's .env (not loaded into the environment)."""
    value = os.environ.get(name)
    if value is None and os.environ.get("NEXUS_SKIP_ENV_FILE", "0").strip() in ("", "0"):
        try:
            from dotenv import dotenv_values
            import paths
            value = dotenv_values(paths.ENV_FILE).get(name) if os.path.isfile(paths.ENV_FILE) else None
        except (ImportError, OSError, UnicodeDecodeError):
            value = None
    return (value or "").strip()


@dataclass(frozen=True)
class Settings:
    url: str = DEFAULT_URL
    model: str = DEFAULT_MODEL
    num_ctx: int = DEFAULT_CTX
    timeout_s: float = DEFAULT_TIMEOUT_S

    @classmethod
    def from_env(cls, **override) -> Settings:
        def number(name, default, kind):
            raw = _env(name)
            try:
                value = kind(raw) if raw else default
            except ValueError:
                raise ValueError(f"{name} is not a number: {raw!r}") from None
            if value <= 0:
                raise ValueError(f"{name} must be above 0: {raw!r}")
            return value
        values = {"url": _env("NEXUS_LLM_URL") or DEFAULT_URL, "model": _env("NEXUS_LLM_MODEL") or DEFAULT_MODEL,
                  "num_ctx": number("NEXUS_LLM_CTX", DEFAULT_CTX, int),
                  "timeout_s": number("NEXUS_LLM_TIMEOUT_S", DEFAULT_TIMEOUT_S, float)}
        values.update({k: v for k, v in override.items() if v is not None})
        values["url"] = check_loopback(values["url"])
        return cls(**values)


@dataclass
class Reply:
    data: dict                       # the parsed answer, valid against the schema
    raw: str
    model: str
    prompt_tokens: int | None        # Ollama's prompt_eval_count
    response_tokens: int | None      # eval_count
    seconds: float                   # the whole call, wall clock (Ollama's total_duration when given)
    extra: dict = field(default_factory=dict)


def estimate_tokens(text: str) -> int:
    """A low estimate of `text`'s tokens: 4 ASCII characters or 2 others a token. Used only to refuse
    an input that cannot fit; Ollama's own count is checked after the call."""
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    return ascii_chars // 4 + (len(text) - ascii_chars) // 2


def validate(value, schema: dict, path: str = "$") -> list[str]:
    """What in `value` does not fit `schema` (the JSON-schema subset the tasks use: type, enum, minimum,
    maximum, properties, required, additionalProperties false, items, minItems, maxItems)."""
    errors: list[str] = []
    kinds = schema.get("type")
    if kinds is not None:
        kinds = [kinds] if isinstance(kinds, str) else list(kinds)
        if not any(_is_type(value, k) for k in kinds):
            return [f"{path}: expected {'/'.join(kinds)}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: below {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: above {schema['maximum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        errors += [f"{path}: missing {k}" for k in schema.get("required", []) if k not in value]
        if schema.get("additionalProperties") is False:
            errors += [f"{path}: unexpected {k}" for k in value if k not in props]
        for k, sub in props.items():
            if k in value:
                errors += validate(value[k], sub, f"{path}.{k}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                errors += validate(item, schema["items"], f"{path}[{i}]")
    return errors


def _is_type(value, kind: str) -> bool:
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    python = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}.get(kind)
    return python is not None and isinstance(value, python)


class OllamaClient:
    """One Ollama server. `session` and `clock` are for tests."""

    def __init__(self, settings: Settings | None = None, session=None, clock=time.monotonic):
        self.settings = settings or Settings.from_env()
        check_loopback(self.settings.url)
        self.session = session or requests.Session()
        self._clock = clock

    @property
    def model(self) -> str:
        return self.settings.model

    def chat(self, messages: list[dict], schema: dict, *, num_ctx: int | None = None) -> Reply:
        """The model's answer to `messages`, parsed and checked against `schema`."""
        ctx = num_ctx or self.settings.num_ctx
        limit = int(ctx * CTX_LIMIT_SHARE)
        guess = estimate_tokens("".join(m.get("content", "") for m in messages) + json.dumps(schema))
        if guess > limit:
            raise LlmContextExceeded(f"the input (at least ~{guess} tokens) does not fit {limit} of num_ctx {ctx}",
                                     prompt_tokens=guess)
        body = {"model": self.settings.model, "messages": messages, "stream": False, "format": schema,
                "options": {"num_ctx": ctx, "temperature": 0}}
        start = self._clock()
        reply = self._post("/api/chat", body)
        seconds = self._clock() - start
        if reply.get("total_duration"):
            seconds = reply["total_duration"] / 1e9
        prompt_tokens, response_tokens = reply.get("prompt_eval_count"), reply.get("eval_count")
        known = {"prompt_tokens": prompt_tokens, "response_tokens": response_tokens, "seconds": seconds}
        if prompt_tokens is not None and prompt_tokens > limit:
            raise LlmContextExceeded(f"the input took {prompt_tokens} tokens, over {limit} of num_ctx {ctx}", **known)
        raw = ((reply.get("message") or {}).get("content") or "")
        try:
            data = json.loads(raw)
        except ValueError:
            raise LlmInvalid("the answer is not JSON", raw=raw, **known) from None
        problems = validate(data, schema)
        if problems:
            raise LlmInvalid("the answer does not fit the schema: " + "; ".join(problems[:5]), raw=raw, **known)
        return Reply(data=data, raw=raw, model=reply.get("model") or self.settings.model,
                     prompt_tokens=prompt_tokens, response_tokens=response_tokens, seconds=seconds,
                     extra={k: reply[k] for k in ("load_duration", "prompt_eval_duration", "eval_duration")
                            if k in reply})

    def _post(self, path: str, body: dict) -> dict:
        last: Exception | None = None
        for _attempt in range(RETRIES + 1):
            try:
                resp = self.session.post(self.settings.url + path, json=body, timeout=self.settings.timeout_s)
            except (requests.ConnectionError, requests.Timeout) as e:
                last = e
                continue
            if resp.status_code != 200:
                raise LlmUnavailable(f"Ollama answered {resp.status_code}: {resp.text[:300]}")
            try:
                return resp.json()
            except ValueError:
                raise LlmUnavailable("Ollama's reply is not JSON") from None
        raise LlmUnavailable(f"no answer from {self.settings.url} after {RETRIES + 1} tries: {last}")

    def _get(self, path: str) -> dict:
        try:
            resp = self.session.get(self.settings.url + path, timeout=10)
        except (requests.ConnectionError, requests.Timeout) as e:
            raise LlmUnavailable(f"no answer from {self.settings.url}: {e}") from None
        if resp.status_code != 200:
            raise LlmUnavailable(f"Ollama answered {resp.status_code} to {path}")
        try:
            return resp.json()
        except ValueError:
            raise LlmUnavailable(f"Ollama's reply to {path} is not JSON") from None

    def version(self) -> str:
        return str(self._get("/api/version").get("version", ""))

    def models(self) -> list[str]:
        """The models Ollama has (GET /api/tags)."""
        return [m.get("name", "") for m in self._get("/api/tags").get("models", [])]

    def loaded(self) -> list[dict]:
        """The models in memory (GET /api/ps, what `ollama ps` prints): name, size, size_vram, expires_at."""
        return list(self._get("/api/ps").get("models", []))
