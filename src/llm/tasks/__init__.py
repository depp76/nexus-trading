"""The LLM's tasks (docs/dart_llm_plan.md 5). Each module has TASK (its name in llm.db), TASK_VERSION
(raised whenever its prompt, its input or its schema changes, so an old answer is not reused) and SCHEMA
(the JSON schema Ollama's `format` constrains the answer to)."""
