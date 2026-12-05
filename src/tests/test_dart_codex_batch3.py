"""tests/test_dart_codex_batch3.py -- code review/codex.md 2026-12-06, third
batch (docs/ui.md 8.92): the Q4 and quarter maths take the previous quarter's
and the annual's version first, as the query does (P0 2, P0 3); an XBRL
package's segments are taken only for the report's own period end (P0 4)."""
import io
import unittest
import zipfile

from data.dart import financials as fin
from data.dart import query
from data.dart.migrations import connect
from data.dart.segments import xbrl
from tests.test_dart import _is_rows, _TmpMixin

CORP, STOCK = "00777777", "777777"
Q3, ANNUAL = "11014", "11011"


class _Fin(_TmpMixin, unittest.TestCase):

    def setUp(self):
        super().setUp()
        self.conn = connect(self.db)
        self.addCleanup(self.conn.close)
        self.conn.execute("INSERT INTO company(corp_code, stock_code, corp_name, fiscal_month) "
                          "VALUES (?, ?, 'x', 12)", (CORP, STOCK))

    def store(self, reprt, rev, rcept):
        """Q3: cumulative revenue `rev` ("" = no revenue line), operating income 30 cumulative;
        annual: revenue `rev`, operating income 40."""
        if reprt == Q3:
            rows = _is_rows("30" if rev else "", "10", "5", "", rcept, add={"rev": rev, "op": "30", "ni": "15"})
        else:
            rows = _is_rows(rev, "40", "20", "", rcept)
        fin.store_period(self.conn, CORP, 2025, reprt, "OFS", rows)

    def q4(self, metric, as_of):
        rows = query.get_financials(STOCK, conn=self.conn, as_of=as_of, metrics=[metric])
        return next(((r["value_q"], r["value_ytd"]) for r in rows if (r["fiscal_year"], r["fiscal_q"]) == (2025, 4)),
                    None)


class TestQ4UsesTheQ3Version(_Fin):
    """P0 2: a Q3 correction without revenue leaves no Q3 revenue, so the
    annual that follows has no Q4 revenue either."""

    def test_revenue_a_correction_dropped_is_not_subtracted(self):
        self.store(Q3, "90", "20251114000001")
        self.store(Q3, "", "20251120000002")                # the correction has no revenue line
        self.store(ANNUAL, "130", "20260310000003")
        self.assertEqual(self.q4("revenue", "2026-03-31"), (None, 130.0))
        self.assertEqual(self.q4("op_income", "2026-03-31"), (10.0, 40.0))

    def test_the_original_counts_while_it_is_the_version(self):
        self.store(Q3, "90", "20251114000001")
        self.store(ANNUAL, "130", "20260310000003")
        self.store(Q3, "", "20260320000004")                # corrected after the annual
        self.assertEqual(self.q4("revenue", "2026-03-15"), (40.0, 130.0))
        self.assertEqual(self.q4("revenue", "2026-03-31"), (40.0, 130.0))   # no restated row without revenue


class TestQ4UsesTheAnnualVersion(_Fin):
    """P0 3: an annual correction dropped revenue; a later Q3 correction does
    not bring the original annual's revenue back."""

    def test_a_dropped_annual_metric_stays_dropped(self):
        self.store(Q3, "90", "20251114000001")
        self.store(ANNUAL, "130", "20260310000002")
        self.store(ANNUAL, "", "20260315000003")            # annual correction without revenue
        self.store(Q3, "95", "20260320000004")              # then the Q3 is corrected
        for day in ("2026-03-16", "2026-03-31"):
            self.assertIsNone(self.q4("revenue", day), day)
        self.assertEqual(self.q4("op_income", "2026-03-31"), (10.0, 40.0))


def _package(facts):
    """A minimal XBRL zip: one segment revenue fact per (member, start, end, value)."""
    ctx, vals = [], []
    for i, (member, start, end, value) in enumerate(facts):
        ctx.append(f'<xbrli:context id="c{i}"><xbrli:entity><xbrli:identifier scheme="x">1</xbrli:identifier>'
                   f'<xbrli:segment><xbrldi:explicitMember dimension="ifrs-full:SegmentsAxis">{member}'
                   f'</xbrldi:explicitMember></xbrli:segment></xbrli:entity><xbrli:period>'
                   f'<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>'
                   f'</xbrli:period></xbrli:context>')
        vals.append(f'<ifrs-full:Revenue contextRef="c{i}" unitRef="KRW" decimals="0">{value}</ifrs-full:Revenue>')
    doc = ('<xbrli:xbrl xmlns:xbrli="http://www.xbrl.org/2003/instance" '
           'xmlns:xbrldi="http://xbrl.org/2006/xbrldi" xmlns:ifrs-full="https://xbrl.ifrs.org/taxonomy/2023-03-23/ifrs-full">'
           + "".join(ctx) + "".join(vals) + "</xbrli:xbrl>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("entity_2025-09-30.xbrl", doc)
    return buf.getvalue()


class TestXbrlPeriod(unittest.TestCase):
    """P0 4: last year's comparative segments are not this year's."""

    def test_only_comparatives_give_no_candidates(self):
        body = _package([("dart:AMember", "2024-07-01", "2024-09-30", 60),
                         ("dart:BMember", "2024-07-01", "2024-09-30", 40)])
        self.assertEqual(xbrl.xbrl_candidates(body, "CFS", "2025-09"), [])
        self.assertTrue(xbrl.xbrl_candidates(body, "CFS"))                 # without the end: the latest is taken

    def test_the_report_period_is_taken_over_a_later_one(self):
        body = _package([("dart:AMember", "2025-07-01", "2025-09-30", 70),
                         ("dart:BMember", "2025-07-01", "2025-09-30", 30),
                         ("dart:AMember", "2024-07-01", "2024-09-30", 60)])
        got = xbrl.xbrl_candidates(body, "CFS", "2025-09")
        self.assertTrue(got)
        self.assertTrue(all("2025-09-30" in c.label for c in got))


if __name__ == "__main__":
    unittest.main()
