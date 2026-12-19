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


class TestReadingFallbacks(unittest.TestCase):
    """What the 2026-12-19 pilot showed: right answers lost to the model's period label, to an adjustment the
    parser does not list and to layouts the parser splits otherwise."""

    def _refs(self, note):
        return sl.candidate_tables(_doc(note), True)

    def test_the_models_period_label_does_not_block_amounts_that_reconcile(self):
        # "당분기" over cumulative amounts: the model answers span q, the amounts fit the cumulative revenue.
        answer = dict(ANSWER, segments_are="columns", adjustment_names=[], amount_line="순매출액", span="q")
        note = "<P>(단위 : 백만원)</P>" + _table([["순매출액", "300", "77"]], [["구 분", "가부문", "나부문"]])
        r = sl.read_answer(answer, self._refs(note), 177 * E, 377 * E, 3)
        self.assertEqual((r.status, r.basis), ("pass", "ytd"))

    def test_an_adjustment_the_reading_lacks_is_left_out(self):
        r = sl.read_answer(dict(ANSWER, adjustment_names=["연결조정"]), self._refs(NOTE), None, 1050 * E, 4)
        self.assertEqual(r.status, "pass")
        self.assertEqual(r.candidate.adjust, [])

    def test_a_caption_row_inside_the_table_is_read_from_the_cells(self):
        html = ("<TABLE><TR><TD COLSPAN=\"4\">(단위: 천원)</TD></TR>"
                "<TR><TD>구분</TD><TD>장비부문</TD><TD>충전기부문</TD><TD>합계</TD></TR>"
                "<TR><TD COLSPAN=\"4\">부문별 손익</TD></TR>"
                "<TR><TD>매출액</TD><TD>184,811,407</TD><TD>12,408,370</TD><TD>197,219,777</TD></TR>"
                "<TR><TD>영업이익</TD><TD>3,913,856</TD><TD>715,546</TD><TD>4,629,402</TD></TR></TABLE>")
        answer = dict(ANSWER, segments_are="columns", segment_names=["장비부문", "충전기부문"], adjustment_names=[],
                      amount_line="매출액", unit="thousand")
        r = sl.read_answer(answer, self._refs(html), None, 197_219_777e3, 4)
        self.assertEqual(r.status, "pass")
        self.assertEqual([v for _n, v in r.candidate.items], [184_811_407e3, 12_408_370e3])

    def test_a_prior_period_sub_column_is_never_read(self):
        # Each segment over two sub-columns, 당반기 and 전기; the prior one would reconcile with this revenue.
        html = ("<TABLE><TR><TD ROWSPAN=\"2\">구 분</TD><TD COLSPAN=\"2\">가부문</TD><TD COLSPAN=\"2\">나부문</TD></TR>"
                "<TR><TD>당반기</TD><TD>전기</TD><TD>당반기</TD><TD>전기</TD></TR>"
                "<TR><TD>매출액</TD><TD>100</TD><TD>600</TD><TD>50</TD><TD>400</TD></TR></TABLE>")
        answer = dict(ANSWER, segments_are="columns", adjustment_names=[], amount_line="매출액")
        self.assertEqual(sl.read_answer(answer, self._refs("<P>(단위 : 백만원)</P>" + html), None, 1000 * E, 2).status,
                         "fail")
        r = sl.read_answer(answer, self._refs("<P>(단위 : 백만원)</P>" + html), None, 150 * E, 2)
        self.assertEqual(r.status, "pass")
        self.assertEqual([v for _n, v in r.candidate.items], [100 * E, 50 * E])

    def test_only_the_named_amount_line_is_read(self):
        # Review 2026-12-19 (codex P1): another line adding up is no pass for an answer naming a line that is
        # not there, or one that does not add up. (A gross revenue line named alone: see the net-line test.)
        note = "<P>(단위 : 백만원)</P>" + _table(
            [["가부문", "700", "100", "600"], ["나부문", "450", "50", "400"]], [["구분", "총매출액", "내부매출액", "순매출액"]])
        refs = self._refs(note)
        answer = dict(ANSWER, adjustment_names=[], amount_line="순매출액")
        self.assertEqual(sl.read_answer(answer, refs, None, 1000 * E, 4).status, "pass")
        for line in ("내부매출액", "missing", ""):
            with self.subTest(line=line):
                self.assertEqual(sl.read_answer(dict(answer, amount_line=line), refs, None, 1000 * E, 4).status,
                                 "fail")

    def test_the_net_line_of_the_same_segments_is_taken_over_the_gross_one(self):
        note = "<P>(단위 : 백만원)</P>" + _table(
            [["가부문", "700", "100", "600"], ["나부문", "450", "50", "400"], ["내부거래 제거", "(150)", "", ""]],
            [["구분", "총매출액", "내부매출액", "외부매출액"]])
        answer = dict(ANSWER, adjustment_names=["내부거래 제거"], amount_line="총매출액")
        r = sl.read_answer(answer, self._refs(note), None, 1000 * E, 4)
        self.assertEqual(r.status, "pass")
        self.assertEqual(([v for _n, v in r.candidate.items], r.candidate.adjust), ([600 * E, 400 * E], []))

    def test_a_gross_line_named_alone_passes_on_the_net_line(self):
        # 기아, 휴림로봇 (2026-12-19 pilot): 총매출액 named, no elimination; 순매출액 adds up on its own.
        note = "<P>(단위 : 백만원)</P>" + _table(
            [["가부문", "700", "(100)", "600"], ["나부문", "450", "(50)", "400"]],
            [["구분", "총매출액", "내부매출액", "순매출액"]])
        answer = dict(ANSWER, adjustment_names=[], amount_line="총매출액")
        r = sl.read_answer(answer, self._refs(note), None, 1000 * E, 4)
        self.assertEqual(r.status, "pass")
        self.assertEqual([v for _n, v in r.candidate.items], [600 * E, 400 * E])
        agency = note.replace("총매출액", "총영업수익").replace("순매출액", "순영업수익")
        r = sl.read_answer(dict(answer, amount_line="총영업수익"), self._refs(agency), None, 1000 * E, 4)
        self.assertEqual((r.status, r.candidate.label), ("pass", "llm col 순영업수익 (net)"))
        # Only a line labelled as net revenue: another one that happens to add up is not taken.
        other = note.replace("순매출액", "영업이익")
        self.assertEqual(sl.read_answer(answer, self._refs(other), None, 1000 * E, 4).status, "fail")

    def test_an_elimination_named_by_its_heading(self):
        # 한솔케미칼 (2026-12-19 pilot): "부문간 제거한 금액" heads one elimination column per segment.
        note = "<P>(단위 : 백만원)</P>" + _table(
            [["수익(매출액)", "600", "450", "0", "(50)", "1,000"]],
            [["구분", ("영업부문", 2), ("부문간 제거한 금액", 2), ("합계", 1, 2)],
             ["", "가부문", "나부문", "가부문", "나부문"]])
        answer = dict(ANSWER, segments_are="columns", adjustment_names=["부문간 제거한 금액"],
                      amount_line="수익(매출액)")
        r = sl.read_answer(answer, self._refs(note), None, 1000 * E, 4)
        self.assertEqual(r.status, "pass")
        self.assertEqual(sum(v for _n, v in r.candidate.adjust), -50 * E)
        # A name that heads nothing is still left out, and the gross amounts alone do not add up.
        stray = dict(answer, adjustment_names=["연결조정"])
        self.assertEqual(sl.read_answer(stray, self._refs(note), None, 1000 * E, 4).status, "fail")

    def test_a_residual_against_the_tables_total_is_no_pass(self):
        # Review 2026-12-19 (codex P0): 600 + 450 against revenue 1,000 is 5 % off, though the total line says
        # 1,000; only with the elimination row named do the lines themselves add up.
        refs = self._refs(NOTE)
        self.assertEqual(sl.read_answer(dict(ANSWER, adjustment_names=[]), refs, None, 1000 * E, 4).status, "fail")
        self.assertEqual(sl.read_answer(ANSWER, refs, None, 1000 * E, 4).status, "pass")

    def test_a_line_named_twice_is_refused(self):
        # Review 2026-12-19 (codex P0, gemini P0): one row counted twice must never add up to a pass.
        refs = self._refs(NOTE)
        for seg, adj, revenue in ((["가부문", "가부문", "나부문"], [], 1650), (["가부문", "나부문", "부문간 내부거래 제거"], [], 1000),
                                  (["가부문", "나부문"], ["가부문"], 1650), (["가부문", "가 부문", "나부문"], [], 1650)):
            with self.subTest(seg=seg, adj=adj):
                r = sl.read_answer(dict(ANSWER, segment_names=seg, adjustment_names=adj), refs, None, revenue * E, 4)
                self.assertNotEqual(r.status, "pass")

    def test_a_prior_period_caption_and_kinds_of_sale_are_no_pass(self):
        # Review 2026-12-19 (gemini P0): the table's own caption decides the period, and a split by kind of sale
        # adds up to the revenue in every company.
        prior = "<P>(단위 : 백만원)</P><P>&lt;전기&gt;</P>" + _table([["가부문", "600"], ["나부문", "400"]], [["구분", "매출액"]])
        answer = dict(ANSWER, adjustment_names=[], when="cur")
        self.assertNotEqual(sl.read_answer(answer, self._refs(prior), None, 1000 * E, 4).status, "pass")
        sales = "<P>(단위 : 백만원)</P>" + _table([["제품매출", "600"], ["상품매출", "400"]], [["구분", "매출액"]])
        r = sl.read_answer(dict(answer, segment_names=["제품매출", "상품매출"]), self._refs(sales), None, 1000 * E, 4)
        self.assertEqual(r.status, "fail")
        self.assertIn("not segments", r.reason)
        customers = "<P>(단위 : 백만원)</P><P>매출처별 정보</P>" + _table([["주요고객 A", "600"], ["주요고객 B", "400"]], [["고객", "매출액"]])
        r = sl.read_answer(dict(answer, segment_names=["주요고객 A", "주요고객 B"]), self._refs(customers), None, 1000 * E, 4)
        self.assertEqual(r.status, "fail")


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

    def test_a_regional_breakdown_of_the_rules_is_counted_apart(self):
        self.db.row_factory = __import__("sqlite3").Row
        self.db.execute("INSERT INTO segment_rev(corp_code, fiscal_year, fiscal_q, level, segment_raw, segment_code, "
                        "revenue, source, check_status, rcept_no, rcept_dt, axis) VALUES ('00000001', 2025, 4, "
                        "'segment', '국내', '국내', 1, 'html_segment', 'ok', '20260310000001', '2026-03-10', 'region')")
        client = self._client(ollama(json.dumps(dict(ANSWER, table=-1))))
        r = pilot.run_case(self.db, self.cache, client, self.store, self.case, regression=True)
        self.assertEqual(r.regression, "lost_region")
        self.assertIn("lost_region 1", pilot.render_markdown([r], "qwen4:35b-a3b", True))
        self.db.execute("UPDATE segment_rev SET axis = 'segment'")
        again = pilot.run_case(self.db, self.cache, client, self.store, self.case, regression=True)
        self.assertEqual(again.regression, "lost")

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
