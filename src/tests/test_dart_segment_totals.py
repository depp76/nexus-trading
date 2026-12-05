"""tests/test_dart_segment_totals.py -- docs/ui.md 8.93: more names of the
consolidated total row, and the single-segment statement outside the
consolidated notes."""
import tempfile
import unittest

from data.dart import segments as seg
from data.dart.segments.slices import save_slice
from tests.test_dart_segments import E, _doc, _table


class TestTotalNames(unittest.TestCase):

    def test_names_of_the_consolidated_total(self):
        for name in ("연결후금액", "연결조정후", "연결장부가액", "공시재무제표", "연결재무제표", "연결기업", "부문계",
                     "차감계", "계속사업소계", "조정후", "전체", "합계(주1)", "합계 (주3)"):
            self.assertTrue(seg.is_total(name), name)
        for name in ("한시점에인식", "- 제거", "연결조정", "지배기업", "기타", "전체사업부"):
            self.assertFalse(seg.is_total(name), name)

    def test_a_named_total_row_is_not_a_segment(self):
        # 한국기업평가-like: two companies and the amount after consolidation.
        note = "<P>(단위 : 백만원)</P>" + _table([["한국기업평가", "45"], ["이크레더블", "42"], ["연결후금액", "87"]],
                                                 [["구분", "외부고객으로부터의수익"]])
        cands, _single = seg.document_candidates(seg.segment_region(_doc(note), True))
        c, _b, _r, status = seg.choose(cands, None, 87 * E)
        self.assertEqual((status, [n for n, _ in c.items]), ("ok", ["한국기업평가", "이크레더블"]))


def _report(consolidated_notes: str, separate_notes: str = "", business: str = "") -> str:
    return ('<DOCUMENT><TITLE ATOC="Y">II. 사업의 내용</TITLE><TITLE ATOC="Y">1. 사업의 개요</TITLE>'
            f'<TITLE ATOC="Y">2. 주요 제품 및 서비스</TITLE><P>{business}</P><TITLE ATOC="Y">III. 재무에 관한 사항</TITLE>'
            f'<TITLE ATOC="Y">3. 연결재무제표 주석</TITLE><P>1. 일반사항</P>{consolidated_notes}'
            f'<TITLE ATOC="Y">4. 재무제표</TITLE><TITLE ATOC="Y">5. 재무제표 주석</TITLE><P>1. 일반사항</P>'
            f'{separate_notes}<TITLE ATOC="Y">6. 배당에 관한 사항</TITLE></DOCUMENT>')


class TestSingleSegmentElsewhere(unittest.TestCase):

    def _single(self, doc):
        cache = tempfile.mkdtemp()
        save_slice(cache, "20250101000001", seg.slice_document(doc))
        return seg.fetch_document(None, "20250101000001", "CFS", cache)[1]

    def test_the_separate_notes_statement(self):
        # 메디톡스-like: the group's notes say nothing, the parent's say "단일부문".
        doc = _report("<P>2. 중요한 회계정책</P>",
                      "<P>4. 영업부문</P><P>회사는 보고부문이 단일부문이므로 부문별 정보를 공시하지 않습니다.</P>")
        self.assertTrue(self._single(doc))

    def test_the_business_section_statement(self):
        doc = _report("<P>2. 중요한 회계정책</P>", business="회사는 단일 사업부문으로 사업을 영위하고 있습니다.")
        self.assertTrue(self._single(doc))

    def test_nothing_anywhere(self):
        self.assertFalse(self._single(_report("<P>2. 중요한 회계정책</P>")))

    def test_consolidated_segments_are_not_overridden(self):
        note = ('<P>4. 영업부문</P><P>(단위 : 백만원)</P>'
                + _table([["가부문", "60"], ["나부문", "40"], ["합계", "100"]], [["구분", "매출액"]]))
        doc = _report(note, "<P>4. 영업부문</P><P>회사는 단일 영업부문으로 구성되어 있습니다.</P>")
        self.assertFalse(self._single(doc))


if __name__ == "__main__":
    unittest.main()
