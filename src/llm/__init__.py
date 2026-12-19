"""The local LLM (docs/dart_llm_plan.md): an Ollama server on the Mac mini's loopback.

Stage 1 (2026-12-19): the client (`llm.client`), the record of every reading (`llm.store`, llm.db) and
the first task, `llm.tasks.segment_locate`. The LLM answers where things are -- a table, its rows, the
unit, the period -- and never a number: the amounts are read by the DART parsers from the place it names
and must pass their check (plan 1). Nothing here writes to dart.db.

Only a loopback Ollama is ever called (`client.check_loopback`); no frontier model API is called
from this package.
"""
