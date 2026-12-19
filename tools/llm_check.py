"""Is the local LLM up? (docs/dart_llm_plan.md 3)

    python tools/llm_check.py [--model qwen3.8:27b-mlx]

Prints: the Ollama server and its version, whether the model is there, one short JSON answer with its
time and token counts, and the models in memory (what `ollama ps` shows: name, size, in GPU memory, until
when). Exit 1 when the server or the model is missing or the answer fails. Calls only the loopback server
of NEXUS_LLM_URL.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from llm.client import LlmError, OllamaClient, Settings  # noqa: E402

_SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}, "word": {"type": "string"}},
           "required": ["ok", "word"], "additionalProperties": False}


def _gb(n) -> str:
    return f"{(n or 0) / 1e9:.1f} GB"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the local Ollama server and model.")
    ap.add_argument("--model", help="model to check (default NEXUS_LLM_MODEL or qwen4:35b-a3b)")
    args = ap.parse_args(argv)
    try:
        client = OllamaClient(Settings.from_env(model=args.model))
    except ValueError as e:
        print(f"설정 오류: {e}")
        return 1
    with client:
        return _check(client)


def _check(client: OllamaClient) -> int:
    s = client.settings
    print(f"서버: {s.url}  모델: {s.model}  num_ctx: {s.num_ctx}  시간 제한: {s.timeout_s:.0f}초  think: {s.think}")
    try:
        print(f"Ollama 버전: {client.version()}")
        models = client.models()
    except LlmError as e:
        print(f"연결 실패: {e}")
        print("  → deploy/macos/install.sh llm-status 로 서비스 상태를 보세요.")
        return 1
    if s.model not in models:
        print(f"모델 없음: {s.model}. 있는 모델: {', '.join(models) or '(없음)'}")
        print(f"  → ollama pull {s.model}")
        return 1
    print("모델 있음")
    messages = [{"role": "system", "content": "Answer with JSON only."},
                {"role": "user", "content": 'Reply {"ok": true, "word": "pong"}.'}]
    try:
        reply = client.chat(messages, _SCHEMA, num_ctx=2048)
    except LlmError as e:
        print(f"응답 실패: {e}")
        return 1
    print(f"응답: {reply.raw.strip()}  ({reply.seconds:.1f}초, 입력 {reply.prompt_tokens} · 출력 {reply.response_tokens} 토큰"
          f"{', 모델 적재 ' + format(reply.extra['load_duration'] / 1e9, '.1f') + '초' if reply.extra.get('load_duration') else ''})")
    try:
        loaded = client.loaded()
    except LlmError as e:
        print(f"ollama ps 실패: {e}")
        return 1
    print("올라간 모델 (ollama ps):" if loaded else "올라간 모델 없음")
    for m in loaded:
        print(f"  {m.get('name')}  크기 {_gb(m.get('size'))}  GPU {_gb(m.get('size_vram'))}  "
              f"컨텍스트 {m.get('context_length', '?')}  내려갈 때 {m.get('expires_at', '?')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
