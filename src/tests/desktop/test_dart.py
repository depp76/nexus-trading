"""DART financial DB (docs/dart_db_plan_2026-11-26.md 8): parsing, quarter
maths, corrections, as-of queries, the client's limits and cache, and run_sync's
lock / cancel / budget / no-key behaviour -- all on a fake OpenDART."""
import pytest
import datetime as dt
import io
import json
import os
import tempfile
import unittest
import zipfile

from data.dart import financials as fin
from data.dart import query
from data.dart.client import DartClient
from data.dart.migrations import connect
from data.dart.sync import run_sync


SAMSUNG = "00126380"
SMALL = "00999999"          # separate statements only (OFS)


def _fin_row(sj, aid, nm, ord_, cur, add=None, rcept="20250515000001"):
    return {"rcept_no": rcept, "sj_div": sj, "account_id": aid, "account_nm": nm, "ord": str(ord_),
            "thstrm_amount": cur, "thstrm_add_amount": add, "frmtrm_amount": "", "currency": "KRW"}


def _is_rows(rev, op, ni, owners, rcept, add=None, sj="IS"):
    add = add or {}
    return [
        _fin_row(sj, "ifrs-full_Revenue", "매출액", 1, rev, add.get("rev"), rcept),
        _fin_row(sj, "dart_OperatingIncomeLoss", "영업이익", 5, op, add.get("op"), rcept),
        _fin_row(sj, "ifrs-full_ProfitLoss", "당기순이익", 9, ni, add.get("ni"), rcept),
        _fin_row(sj, "ifrs-full_ProfitLossAttributableToOwnersOfParent", "지배기업 소유주지분", 10, owners,
                 add.get("own"), rcept),
    ]


class FakeResp:
    def __init__(self, payload=None, content=None, status_code=200):
        self._payload, self.status_code = payload, status_code
        self.content = content if content is not None else json.dumps(payload).encode()

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


class FakeDart:
    """A tiny OpenDART: companies, periodic-report list, financials by
    (corp, year, reprt, fs_div). Counts every request."""

    def __init__(self):
        self.requests = []
        self.limit_hit = False
        self.hook = None                  # hook(endpoint, params) -> a reply, an exception raised, or None
        self.list_rows = [
            # Samsung 2025: Q1, H1, Q3 (filed 2025-11-14), and a corrected H1.
            self._lr(SAMSUNG, "005930", "삼성전자", "Y", "분기보고서 (2025.03)", "20250515000001"),
            self._lr(SAMSUNG, "005930", "삼성전자", "Y", "반기보고서 (2025.06)", "20250814000002"),
            self._lr(SAMSUNG, "005930", "삼성전자", "Y", "분기보고서 (2025.09)", "20251114000003"),
            self._lr(SAMSUNG, "005930", "삼성전자", "Y", "[기재정정]반기보고서 (2025.06)", "20250901000004"),
            self._lr(SMALL, "123450", "작은회사", "K", "분기보고서 (2025.03)", "20250515000009"),
            self._lr(SMALL, "123450", "작은회사", "K", "주요사항보고서(자기주식취득결정)", "20250516000010"),
        ]
        self.fin = {
            (SAMSUNG, "2025", "11013", "CFS"): _is_rows("100", "10", "8", "7", "20250515000001"),
            # API serves the newest version of H1: the correction's receipt.
            (SAMSUNG, "2025", "11012", "CFS"): _is_rows("120", "12", "9", "8", "20250901000004",
                                                         add={"rev": "220", "op": "22", "ni": "17", "own": "15"}),
            (SAMSUNG, "2025", "11014", "CFS"): _is_rows("130", "-5", "-3", "-2", "20251114000003",
                                                         add={"rev": "350", "op": "17", "ni": "14", "own": "13"}),
            # The small company has no consolidated statements and reports in CIS only.
            (SMALL, "2025", "11013", "OFS"): _is_rows("1,000", "(50)", "-40", "", "20250515000009", sj="CIS"),
        }
        self.documents: dict = {}         # rcept_no -> document.xml text

    @staticmethod
    def _lr(corp, stock, name, cls, report, rcept):
        return {"corp_code": corp, "stock_code": stock, "corp_name": name, "corp_cls": cls,
                "report_nm": report, "rcept_no": rcept, "rcept_dt": rcept[:8]}

    def corp_zip(self):
        xml = ("<result><list><corp_code>00126380</corp_code><corp_name>삼성전자</corp_name>"
               "<stock_code>005930</stock_code></list><list><corp_code>00999999</corp_code>"
               "<corp_name>작은회사</corp_name><stock_code>123450</stock_code></list>"
               "<list><corp_code>00888888</corp_code><corp_name>은행지주</corp_name>"
               "<stock_code>105560</stock_code></list>"
               "<list><corp_code>00000001</corp_code><corp_name>비상장</corp_name><stock_code> </stock_code></list>"
               "</result>")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("CORPCODE.xml", xml)
        return buf.getvalue()

    def get(self, url, params=None, timeout=None):
        params = dict(params or {})
        self.requests.append((url.rsplit("/", 1)[-1], {k: v for k, v in params.items() if k != "crtfc_key"}))
        ep = url.rsplit("/", 1)[-1]
        if self.hook is not None:
            reply = self.hook(ep, params)
            if reply is not None:
                return reply
        if self.limit_hit:
            return FakeResp({"status": "020", "message": "limit"})
        if ep == "corpCode.xml":
            return FakeResp(content=self.corp_zip())
        if ep == "list.json":
            bgn, end = params["bgn_de"], params["end_de"]
            rows = [r for r in self.list_rows if bgn <= r["rcept_dt"] <= end
                    and (not params.get("corp_cls") or r["corp_cls"] == params["corp_cls"])
                    and (not params.get("corp_code") or r["corp_code"] == params["corp_code"])]
            if not rows:
                return FakeResp({"status": "013", "message": "no data"})
            return FakeResp({"status": "000", "total_page": 1, "list": rows})
        if ep == "fnlttSinglAcntAll.json":
            k = (params["corp_code"], params["bsns_year"], params["reprt_code"], params["fs_div"])
            if k in self.fin:
                return FakeResp({"status": "000", "list": self.fin[k]})
            return FakeResp({"status": "013", "message": "no data"})
        if ep == "document.xml" and params["rcept_no"] in self.documents:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(params["rcept_no"] + ".xml", self.documents[params["rcept_no"]])
            return FakeResp(content=buf.getvalue())
        if ep == "document.xml":
            return FakeResp({"status": "014", "message": "file not found"})
        if ep == "fnlttXbrl.xml":
            return FakeResp({"status": "014", "message": "file not found"})
        return FakeResp({"status": "100", "message": "bad endpoint"})


class _TmpMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)          # registered first: runs after the connections close
        self.dir = self._tmp.name
        self.db = os.path.join(self.dir, "dart.db")
        self.cache = os.path.join(self.dir, "cache")
        self.lock = os.path.join(self.cache, "sync.lock")
        self.fake = FakeDart()

    def factory(self, **kw):
        def make(conn, key, run_id):
            return DartClient(conn, key, self.cache, run_id=run_id, session=self.fake, min_interval=0,
                              backoff=0, **kw)
        return make

    def sync(self, mode="auto", **kw):
        kw.setdefault("client_factory", self.factory())
        return run_sync(mode, "cli", api_key="k" * 40, db_path=self.db, cache_dir=self.cache,
                        lock_path=self.lock, today=dt.date(2025, 11, 26), priority=[], **kw)


# ---- follow-up 2026-11-26: plan items 1-7 -------------------------------------------


BANK = "00888888"


def _doc(titled=True, unit="백만원", note_col=True, three_month=True, owners="지배기업주주지분순이익"):
    """A small report document with a consolidated income statement table."""
    note_head = "<TD>주석</TD>" if note_col else ""
    note = "<TD>4,29</TD>" if note_col else ""
    cols = "<TD>3개월</TD><TD>누적</TD><TD>3개월</TD><TD>누적</TD>" if three_month else "<TD>당기</TD><TD>전기</TD>"

    def row(name, *vals):
        return f"<TR><TD>{name}</TD>{note}" + "".join(f"<TD>{v}</TD>" for v in vals) + "</TR>"
    title = '<TITLE ATOC="Y">2-2. 연결 포괄손익계산서(손익계산서)</TITLE>' if titled else ""
    section = '<TITLE ATOC="Y">2. 연결재무제표</TITLE>' if not titled else ""
    return (f"<DOCUMENT>{section}<TABLE><TR><TD>재무상태표</TD></TR><TR><TD>자산총계</TD><TD>9,999</TD></TR></TABLE>"
            f"{title}<TABLE><TR><TD>(단위 : {unit})</TD></TR></TABLE>"
            f"<TABLE><TR><TD>과목</TD>{note_head}{cols}</TR>"
            + row("Ⅰ.순이자이익", "300", "800", "250", "700")
            + row("1.이자수익", "500", "1,300", "450", "1,200")
            + row("IX.영업이익", "200", "550", "(10)", "400")
            + row("XⅢ.당(분)기연결순이익", "150", "420", "△5", "300")
            + row(owners, "140", "400", "△6", "280")
            + row("비지배지분순이익", "10", "20", "1", "20")
            + "</TABLE></DOCUMENT>")


# ---- review_agy.md (2026-11-26) -----------------------------------------------------


from data.dart import sync as dsync  # noqa: E402

MARCH = "00777777"          # March year end


def _table(rows, head="", cols="<TD>3개월</TD><TD>누적</TD><TD>3개월</TD><TD>누적</TD>", unit="백만원"):
    body = "".join("<TR>" + "".join(f"<TD>{c}</TD>" for c in r) + "</TR>" for r in rows)
    return (f'<DOCUMENT><TITLE>2-2. 연결 손익계산서</TITLE>{head}'
            f"<TABLE><TR><TD>(단위 : {unit})</TD></TR><TR><TD>과목</TD>{cols}</TR>{body}</TABLE>"
            "<TABLE><TR><TD>영업이익</TD><TD>9</TD><TD>9</TD><TD>9</TD><TD>9</TD></TR></TABLE></DOCUMENT>")


if __name__ == "__main__":
    unittest.main()


@pytest.mark.ui
class TestReviewCodex4(_TmpMixin, unittest.TestCase):
    """review_codex.md (2026-11-26, fourth review, base e4518f7)."""

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls._app = QApplication.instance() or QApplication([])     # DartAutoSync builds labels

    def _conn(self):
        conn = connect(self.db)
        self.addCleanup(conn.close)
        return conn

    def _run(self, mode, today, **kw):
        kw.setdefault("client_factory", self.factory())
        return run_sync(mode, "cli", api_key="k" * 40, db_path=self.db, cache_dir=self.cache, lock_path=self.lock,
                        today=today, priority=[], **kw)

    # ---- P1: one statement version per quarter ----
    def test_a_metric_missing_from_a_correction_is_not_taken_from_the_original(self):
        conn = self._conn()
        fin.store_period(conn, SAMSUNG, 2025, "11013", "CFS", _is_rows("100", "10", "8", "7", "20250515000001"))
        corr = [r for r in _is_rows("100", "11", "8", "7", "20250601000009") if r["account_id"] != "ifrs-full_Revenue"]
        fin.store_period(conn, SAMSUNG, 2025, "11013", "CFS", corr)
        conn.commit()

        def q1(as_of=None):
            return {r["metric"]: (r["value_q"], r["rcept_no"])
                    for r in query.get_financials(SAMSUNG, as_of=as_of, conn=conn) if r["fiscal_q"] == 1}
        before, after = q1("2025-05-20"), q1()
        self.assertEqual(before["revenue"], (100.0, "20250515000001"))       # the original, before the correction
        self.assertNotIn("revenue", after)                                   # not 100 next to the correction's 11
        self.assertEqual(after["op_income"], (11.0, "20250601000009"))
        view = dict(conn.execute("SELECT metric, rcept_no FROM v_fin_latest WHERE fiscal_q = 1").fetchall())
        self.assertNotIn("revenue", view)
        self.assertEqual(view["op_income"], "20250601000009")
        conn.execute("INSERT INTO company(corp_code, stock_code, corp_name) VALUES (?, '005930', 'x')", (SAMSUNG,))
        row = query.growth_table("005930", conn=conn)[-1]
        self.assertEqual((row["revenue"], row["op_margin"]), (None, None))

    def test_restated_q4_from_a_later_q3_is_still_used(self):
        conn = self._conn()
        fin.store_period(conn, SAMSUNG, 2025, "11014", "CFS",
                         _is_rows("300", "30", "24", "21", "20251114000001",
                                  add={"rev": "600", "op": "60", "ni": "48", "own": "42"}))
        fin.store_period(conn, SAMSUNG, 2025, "11011", "CFS", _is_rows("1000", "100", "80", "70", "20260320000001"))
        fin.store_period(conn, SAMSUNG, 2025, "11014", "CFS",
                         _is_rows("320", "30", "24", "21", "20260401000002",
                                  add={"rev": "620", "op": "60", "ni": "48", "own": "42"}))
        q4 = {r["metric"]: r for r in query.get_financials(SAMSUNG, conn=conn) if r["fiscal_q"] == 4}
        self.assertEqual((q4["revenue"]["value_q"], q4["revenue"]["lookahead"]), (380.0, True))
        view = conn.execute("SELECT value_q FROM v_fin_latest WHERE fiscal_q = 4 AND metric = 'revenue'").fetchone()
        self.assertEqual(view[0], 380.0)

    # ---- P1: a report DART has not loaded is not progress ----
    def test_unloaded_new_report_is_asked_once_per_run_and_not_counted(self):
        self.fake.list_rows.append(FakeDart._lr(BANK, "105560", "은행지주", "Y", "분기보고서 (2025.09)",
                                                "20251124000040"))
        self._run("init", dt.date(2025, 11, 23))
        n = len(self.fake.requests)
        res = self._run("auto", dt.date(2025, 11, 26))
        asked = [p["fs_div"] for ep, p in self.fake.requests[n:]
                 if ep == "fnlttSinglAcntAll.json" and p["corp_code"] == BANK]
        self.assertEqual(sorted(asked), ["CFS", "OFS"])                      # daily phase only, not again in backfill
        self.assertEqual(res.status, "done")
        self.assertGreaterEqual(res.periods_waiting, 1)
        from ui.dart_sync_thread import DartAutoSync
        s = DartAutoSync(enabled=True, continue_ms=10_000)
        self.addCleanup(s.stop)
        s._on_done({"status": "done", "info": {"calls_left": 100}, "result": dsync.SyncResult(
            "done", "r", periods_fetched=0, periods_waiting=1)})
        self.assertFalse(s._continue_timer.isActive())                       # no run a minute later for it

    # ---- P1: segments wait while the financials await a correction ----
    def test_segments_wait_while_the_correction_is_awaited(self):
        fake = self.fake
        fake.list_rows.append(FakeDart._lr(SAMSUNG, "005930", "삼성전자", "Y", "[기재정정]분기보고서 (2025.09)",
                                           "20251125000030"))
        table = ("<P>(단위 : 원)</P><TABLE><TR><TH>구분</TH><TH>매출액</TH></TR>"
                 "<TR><TD>가부문</TD><TD>100</TD></TR><TR><TD>나부문</TD><TD>51</TD></TR>"
                 "<TR><TD>합계</TD><TD>151</TD></TR></TABLE>")
        fake.documents["20251125000030"] = ("<DOCUMENT><TITLE>3. 연결재무제표 주석</TITLE><TITLE>4. 영업부문(연결)</TITLE>"
                                            + table + "<TITLE>4. 재무제표</TITLE></DOCUMENT>")
        self._run("segments", dt.date(2025, 12, 5), tickers=["005930"])        # 10 days on: awaiting_correction
        conn = self._conn()
        self.assertEqual(conn.execute("SELECT status FROM fin_fetch WHERE rcept_no = '20251125000030'").fetchone()[0],
                         "awaiting_correction")
        self.assertIsNone(conn.execute("SELECT 1 FROM seg_fetch WHERE rcept_no = '20251125000030'").fetchone())
        fake.fin[(SAMSUNG, "2025", "11014", "CFS")] = _is_rows(
            "151", "-5", "-3", "-2", "20251125000030", add={"rev": "371", "op": "17", "ni": "14", "own": "13"})
        self._run("segments", dt.date(2025, 12, 12), tickers=["005930"])       # the retry gets the correction
        self.assertEqual(tuple(conn.execute("SELECT status, source FROM seg_fetch WHERE rcept_no = '20251125000030'")
                               .fetchone()), ("ok", "html_segment"))

    # ---- P2: a summed cumulative follows the quarter before ----
    def test_summed_cumulative_is_recomputed_when_the_quarter_before_is_restored(self):
        conn = self._conn()
        fin.store_period(conn, SAMSUNG, 2025, "11013", "CFS", _is_rows("100", "10", "8", "7", "20250515000001"))
        fin.store_period(conn, SAMSUNG, 2025, "11012", "CFS", _is_rows("50", "5", "4", "3", "20250814000002"))
        h1 = conn.execute("SELECT value_q, value_ytd, ytd_derived FROM fin_std WHERE fiscal_q = 2 "
                          "AND metric = 'revenue'").fetchone()
        self.assertEqual(tuple(h1), (50.0, 150.0, 1))
        fin.store_period(conn, SAMSUNG, 2025, "11013", "CFS", _is_rows("110", "10", "8", "7", "20250515000001"))
        h1 = conn.execute("SELECT value_q, value_ytd FROM fin_std WHERE fiscal_q = 2 AND metric = 'revenue'").fetchone()
        self.assertEqual(tuple(h1), (50.0, 160.0))                           # the reported 50 kept, the sum redone

    # ---- P2: DART's own 020 is a limit stop ----
    def test_server_limit_is_a_structured_limit_stop(self):
        def hook(ep, params):
            if ep == "fnlttSinglAcntAll.json":
                return FakeResp({"status": "020", "message": "limit"})
        self.fake.hook = hook
        res = self.sync("auto")
        self.assertEqual((res.status, res.stop_reason), ("partial", "server_limit"))
        st = dsync.collection_status(self.db, today=dt.date.fromisoformat(dsync.kst_today()))
        self.assertEqual(st["calls_left"], 0)                                # every collector now waits for tomorrow
        from ui.dart_sync_thread import DartAutoSync
        s = DartAutoSync(enabled=True, continue_ms=10_000, reset_ms=lambda: 60_000)
        self.addCleanup(s.stop)
        s._on_done({"status": "partial", "error": res.error, "info": {"calls_left": 500}, "result": dsync.SyncResult(
            "partial", "r", periods_fetched=3, stop_reason="server_limit")})
        self.assertFalse(s._continue_timer.isActive())
        self.assertTrue(s._reset_timer.isActive())
        self.assertEqual(s.label.text(), "DART 한도 소진")
        self.assertIn("020", s.limit_label.text())


