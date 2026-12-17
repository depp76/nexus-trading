"""ui/dart_financials_model.py — moved to services/dart_financials.py on 2026-12-17 (the web
server's 기업 정보 tab uses it too, and server/ imports nothing from ui/). This name is the
same module object, so `fm.<name>` and a test's patch reach the one copy."""
import sys

from services import dart_financials as _model

sys.modules[__name__] = _model
