"""llm.tasks.segment_locate and llm.pilot (docs/dart_llm_plan.md 5-6) on a synthetic segment note: the model
sees no amount, the parser reads the place it names and the check decides."""
import json
import unittest

from data.dart.segments import slices
from llm import pilot
from llm import store as ls
from llm.tasks import segment_locate as sl
from tests.test_dart_segments import _doc, _table
from tests.test_llm_client import FakeSession, ollama

E = 1e6
NOTE = ("<P>보고부문별 매출 정보는 다음과 같습니다.</P><P>(단위 : 백만원)</P>"
        + _table([["가부문", "600", "70"], ["나부문", "450", "30"], ["부문간 내부거래 제거", "(50)", ""],
                  ["합계", "1,000", "100"]], [["구분", "매출액", "영업이익"]])
        + "<P>(2) 주요 고객에 대한 정보</P>" + _table([["A사", "300"], ["B사", "200"]], [["고객", "매출"]]))
ANSWER = {"table": 0, "segments_are": "rows", "segment_names": ["가부문", "나부문"],
          "adjustment_names": ["부문간 내부거래 제거"], "amount_line": "매출액", "unit": "million",
          "when": "cur", "span": "unknown"}


class TestTables(unittest.TestCase):
    def test_the_model_sees_names_and_no_amount(self):
        refs = sl.candidate_tables(_doc(NOTE), True)
        self.assertEqual(len(refs), 2)
        first = refs[0].public
        self.assertEqual(first["rows"], ["가부문", "나부문", "부문간 내부거래 제거", "합계"])
        self.assertEqual(first["columns"], ["구분", "매출액", "영업이익"])
        self.assertEqual(first["unit_note"], "백만원")
        text = json.dumps([r.public for r in refs], ensure_ascii=False)
        for amount in ("600", "450", "1,000", "(50)", "300", "200"):
            self.assertNotIn(amount, text)
        self.assertEqual(refs[1].public["before"], "(2) 주요 고객에 대한 정보")    # not the table before it

    def test_messages_carry_the_schema_free_payload(self):
        refs = sl.candidate_tables(_doc(NOTE), True)
        msgs = sl.build_messages(refs, "테스트", 2025, 4, None, 1000 * E)
        self.assertEqual(msgs[0]["role"], "system")
        payload = json.loads(msgs[1]["content"])
        self.assertEqual((payload["report"], payload["revenue_of_the_period"]["cumulative"]), ("2025 연간", "10 억원"))
        self.assertEqual(len(payload["tables"]), 2)


class TestReadAnswer(unittest.TestCase):
    def setUp(self):
        self.refs = sl.candidate_tables(_doc(NOTE), True)

    def test_the_parser_reads_the_named_place_and_it_reconciles(self):
        r = sl.read_answer(ANSWER, self.refs, None, 1000 * E, 4)
        self.assertEqual(r.status, "pass")
        self.assertEqual([(n, v) for n, v in r.candidate.items], [("가부문", 600 * E), ("나부문", 450 * E)])
        self.assertEqual([v for _n, v in r.candidate.adjust], [-50 * E])
        self.assertEqual(r.basis, "ytd")

    def test_a_name_not_in_the_table_or_a_wrong_sum_is_refused(self):
        self.assertEqual(sl.read_answer(dict(ANSWER, segment_names=["가부문", "다부문"]), self.refs, None, 1000 * E, 4)
                         .status, "fail")
        wrong = sl.read_answer(ANSWER, self.refs, None, 2000 * E, 4)
        self.assertEqual(wrong.status, "fail")
        self.assertIn("does not reconcile", wrong.reason)
        # The customers' table adds up to nothing of the kind.
        customers = dict(ANSWER, table=1, segment_names=["A사", "B사"], adjustment_names=[])
        self.assertEqual(sl.read_answer(customers, self.refs, None, 1000 * E, 4).status, "fail")

    def test_no_table_and_bad_answers(self):
        self.assertEqual(sl.read_answer(dict(ANSWER, table=-1), self.refs, None, 1000 * E, 4).status, "no_table")
        self.assertEqual(sl.read_answer(dict(ANSWER, table=7), self.refs, None, 1000 * E, 4).status, "bad_answer")
        self.assertEqual(sl.read_answer(dict(ANSWER, segment_names=["가부문"]), self.refs, None, 1000 * E, 4).status,
                         "bad_answer")

    def test_the_wrong_orientation_reads_nothing(self):
        self.assertEqual(sl.read_answer(dict(ANSWER, segments_are="columns"), self.refs, None, 1000 * E, 4).status,
                         "fail")


class TestPilot(unittest.TestCase):
    """run_case end to end on a temporary dart.db and slice cache, with a fake Ollama."""

    def setUp(self):
        import tempfile
        from data.dart import migrations
        self.dir = tempfile.TemporaryDirectory()
        self.db = migrations.connect(f"{self.dir.name}/dart.db")
        c = self.db
        c.execute("INSERT INTO company(corp_code, stock_code, corp_name) VALUES ('00000001', '000001', '테스트')")
        c.execute("INSERT INTO filing(rcept_no, corp_code, reprt_code, bsns_year, rcept_dt, report_nm) "
                  "VALUES ('20260310000001', '00000001', '11011', 2025, '2026-03-10', '사업보고서 (2025.12)')")
        c.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no, fs_div) VALUES "
                  "('20260310000001', 'ok', '20260310000001', 'CFS')")
        c.execute("INSERT INTO fin_std(corp_code, fiscal_year, fiscal_q, fs_div, metric, value_q, value_ytd, rcept_no, "
                  "rcept_dt) VALUES ('00000001', 2025, 4, 'CFS', 'revenue', 260e6, 1000e6, '20260310000001', "
                  "'2026-03-10')")
        c.execute("INSERT INTO seg_fetch(rcept_no, status, source) VALUES ('20260310000001', 'sum_mismatch', 'xbrl')")
        c.commit()
        self.cache = f"{self.dir.name}/cache"
        slices.save_slice(self.cache, "20260310000001", _doc(NOTE))
        self.store = ls.LlmStore(f"{self.dir.name}/llm.db")
        self.case = pilot.Case("000001", "00000001", "테스트", 2025, 4, "20260310000001", "sum_mismatch")

    def tearDown(self):
        self.store.close()
        self.db.close()
        self.dir.cleanup()

    def _client(self, *answers):
        from llm.client import OllamaClient, Settings
        return OllamaClient(Settings(), session=FakeSession(*answers))

    def test_a_placed_table_passes_and_is_kept(self):
        client = self._client(ollama(json.dumps(ANSWER)))
        self.db.row_factory = __import__("sqlite3").Row
        r = pilot.run_case(self.db, self.cache, client, self.store, self.case)
        self.assertEqual(r.outcome, "통과")
        self.assertEqual(self.store.conn.execute("SELECT outcome FROM llm_extract").fetchone()[0], "ok")
        again = pilot.run_case(self.db, self.cache, client, self.store, self.case)
        self.assertTrue(again.cached)
        self.assertEqual(len(client.session.posts), 1)
        text = pilot.render_markdown([r, again], "qwen4:35b-a3b", False)
        self.assertIn("| 통과 | 2 |", text)

    def test_a_wrong_place_is_rejected_and_a_bad_reply_is_a_format_error(self):
        self.db.row_factory = __import__("sqlite3").Row
        client = self._client(ollama(json.dumps(dict(ANSWER, table=1, segment_names=["A사", "B사"],
                                                     adjustment_names=[]))))
        r = pilot.run_case(self.db, self.cache, client, self.store, self.case)
        self.assertEqual(r.outcome, "거부")
        self.assertEqual(self.store.conn.execute("SELECT outcome FROM llm_extract").fetchone()[0], "rejected")
        other = pilot.Case(**dict(self.case.__dict__, name="다른 이름"))       # another input: asked again
        bad = pilot.run_case(self.db, self.cache, self._client(ollama("{oops")), self.store, other)
        self.assertEqual(bad.outcome, "형식 오류")

    def test_no_slice_is_skipped_without_asking(self):
        self.db.row_factory = __import__("sqlite3").Row
        client = self._client()
        case = pilot.Case(**dict(self.case.__dict__, rcept_no="20260310000002"))
        self.db.execute("INSERT INTO fin_fetch(rcept_no, status, src_rcept_no) VALUES "
                        "('20260310000002', 'ok', '20260310000001')")
        self.assertEqual(pilot.run_case(self.db, self.cache, client, self.store, case).outcome, "건너뜀")
        self.assertEqual(client.session.posts, [])

    def test_cases_come_from_the_gaps(self):
        self.db.row_factory = __import__("sqlite3").Row
        cases = pilot.problem_cases(self.db, ["000001"], 30, today=__import__("datetime").date(2026, 12, 19))
        self.assertEqual([(c.rcept_no, c.rule) for c in cases], [("20260310000001", "sum_mismatch")])


if __name__ == "__main__":
    unittest.main()
