"""data/news/ -- news titles per stock (docs/news_llm_plan.md).

Stages 1-2 (2026-12-22): `kis_titles` (KIS's domestic news-title inquiry) and `pilot_store` (the pilot's
temporary database). Step 3 (same day): `store` (news.db) and `sync` (one night's collection), which the
server runs through `data_fetcher` (services/news_sync.py) while its switch is on. Titles only: KIS gives
no summary, text or link.
"""
