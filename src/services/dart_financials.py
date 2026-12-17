"""Pure maths behind the MA chart's 재무 tab (docs/dart_db_plan_2026-11-26.md 13;
docs/ui.md 8.34). No Qt: built from ``data.dart.query.company_financials`` and
tested on plain dicts. Was ui/dart_financials_model.py until 2026-12-17, when the web
server's 기업 정보 tab came to use it too (services/company_info.py); that name is an
alias of this module, so either import gives the same functions.

- ``quarter_rows``: one row per fiscal quarter (revenue, operating income and
  margin, owners' -- else total -- net income, YoY / QoQ, the operating
  profit-turn flag, derived Q4 †, a correction receipt ⓡ, receipt date).
- ``annual_rows``: one row per fiscal year (the annual report's totals; the
  current year as its cumulative to the latest quarter, compared with the
  same quarters a year before).
- ``kpis``: the four cards (latest quarter revenue, operating income with
  margin, owners' net income, trailing four quarters' revenue).
- ``segment_view``: segment (or product) revenue per fiscal year (annual
  reports, and the newest period of the year in progress) or per quarter
  (cumulatives differenced), shares of the company's revenue, YoY, the CAGR
  over the full years, the check status and source per column and the
  reorganisation notes.

Amounts stay in the reporting currency's unit (``unit_of``: 억원 for KRW,
millions otherwise; plan 4-6).
"""
from __future__ import annotations

from i18n import tr

TURN_LABELS = {"turn_profit": ("흑자전환", "Turned profitable"), "turn_loss": ("적자전환", "Turned to loss"),
               "loss_continued": ("적자지속", "Loss continued")}
CHECK_LABELS = {"ok": ("ok", "ok"), "sum_mismatch": ("합계 불일치", "Sum mismatch"),
                "review": ("확인 필요", "Review"), "na": ("해당 없음", "N/A"),
                # The reading itself raised (seg_fetch 'error'); read again by the next reader version.
                "error": ("읽기 실패", "Read failed"),
                # The amounts add up to the revenue, but the table does not say whether
                # they are the quarter's or the cumulative ones (segment_rev.basis NULL).
                "basis_unknown": ("기간 미확정", "Period unknown")}
# What a breakdown lists (segment_rev.axis): shown where it is not what the level's name says.
AXIS_LABELS = {"segment": ("사업부문", "Segments"), "product": ("제품", "Products"), "region": ("지역", "Regions"),
               "sales_type": ("매출 유형", "Sales types"), "unknown": ("분류 미확인", "Unclassified")}


def axis_label(column: dict) -> str | None:
    """The axis name to show for a segment_view column, None when the column's
    axis is the level's own (segments at the segment level, products at the
    product level), not recorded, or the single segment."""
    axis = column.get("axis")
    if not axis or axis == column.get("level") or column.get("source") == "single":
        return None
    ko, en = AXIS_LABELS.get(axis, (axis, axis))
    return tr(ko, en)


def unit_of(currency: str | None) -> tuple[float, str, str]:
    """(divisor, Korean unit, English unit) for a reporting currency."""
    if (currency or "KRW") == "KRW":
        return 1e8, "억원", "KRW 100M"
    return 1e6, f"백만 {currency}", f"{currency} M"


def growth(cur, base):
    if cur is None or base is None or base <= 0:
        return None
    return cur / base - 1


def _key(r):
    return r["fiscal_year"], r["fiscal_q"]


def quarter_rows(data: dict) -> list[dict]:
    """Oldest quarter first; see the module docstring."""
    corrections = data.get("corrections") or set()
    by: dict = {}
    for r in data.get("rows") or []:
        by.setdefault(_key(r), {})[r["metric"]] = r
    out = []
    for (fy, fq), m in sorted(by.items()):
        rev, op = m.get("revenue"), m.get("op_income")
        ni = m.get("net_income_owners") or m.get("net_income")
        present = [x for x in (rev, op, ni) if x]
        if not present:
            continue
        rv = rev["value_q"] if rev else None
        ov = op["value_q"] if op else None
        out.append({
            "fiscal_year": fy, "fiscal_q": fq, "period_end": present[0]["period_end"],
            "revenue": rv, "revenue_yoy": rev["yoy"] if rev else None, "revenue_qoq": rev["qoq"] if rev else None,
            "op_income": ov, "op_yoy": op["yoy"] if op else None, "op_qoq": op["qoq"] if op else None,
            "op_margin": (ov / rv) if (ov is not None and rv) else None,
            "net_income": ni["value_q"] if ni else None, "net_yoy": ni["yoy"] if ni else None,
            "net_qoq": ni["qoq"] if ni else None, "net_is_owners": bool(m.get("net_income_owners")),
            "turn": op["turn"] if op else None,
            "derived": any(x["derived"] for x in present),
            "lookahead": any(x.get("lookahead") for x in present),
            "corrected": any(x["rcept_no"] in corrections for x in present),
            "rcept_dt": max(x["rcept_dt"] for x in present),
            "rcept_no": max(x["rcept_no"] for x in present),
            "fs_div": present[0]["fs_div"], "currency": present[0].get("currency") or "KRW",
            "ytd": {k: (x["value_ytd"] if x else None) for k, x in (("revenue", rev), ("op_income", op),
                                                                     ("net_income", ni))},
            "annual_restated": _annual_restated(fq, rev, by.get((fy, 3), {}).get("revenue")),
        })
    return _with_unit_suspects(out, data.get("unit_suspects") or ())


def _with_unit_suspects(quarters: list[dict], suspects) -> list[dict]:
    """An empty quarter for every period whose report was not stored because
    its amounts looked unit-shifted (data.dart.financials.unit_suspect /
    bracket_suspect), so the chart and the table show a gap marked
    "단위 오류" instead of skipping the quarter (대산F&B 2023 Q4 went from Q3
    straight to the next year; docs/ui.md 8.161). Only between the first and
    the latest quarter shown: the cards and the header stay on a real report.
    The statement kind and currency are the quarter's before, so the years
    around it are not read as a change of basis."""
    if not quarters or not suspects:
        return quarters
    # A computed Q4 left empty because its Q3 was put aside: say so (code review
    # fable 2026-12-15 DART 1; it was a blank quarter with no reason).
    for q in quarters:
        if (q["fiscal_q"] == 4 and q["derived"] and q["revenue"] is None
                and (q["fiscal_year"], 3) in set(map(tuple, suspects))):
            q["q3_unit_suspect"] = True
    first = (quarters[0]["fiscal_year"], quarters[0]["fiscal_q"])
    last = (quarters[-1]["fiscal_year"], quarters[-1]["fiscal_q"])
    have = {(q["fiscal_year"], q["fiscal_q"]) for q in quarters}
    out = list(quarters)
    for fy, fq in suspects:
        if not first < (fy, fq) < last or (fy, fq) in have:
            continue
        prev = max((q for q in quarters if (q["fiscal_year"], q["fiscal_q"]) < (fy, fq)),
                   key=lambda q: (q["fiscal_year"], q["fiscal_q"]))
        out.append({
            "fiscal_year": fy, "fiscal_q": fq, "period_end": None,
            "revenue": None, "revenue_yoy": None, "revenue_qoq": None,
            "op_income": None, "op_yoy": None, "op_qoq": None, "op_margin": None,
            "net_income": None, "net_yoy": None, "net_qoq": None, "net_is_owners": prev["net_is_owners"],
            "turn": None, "derived": False, "lookahead": False, "corrected": False,
            "rcept_dt": "", "rcept_no": "", "fs_div": prev["fs_div"], "currency": prev["currency"],
            "ytd": {"revenue": None, "op_income": None, "net_income": None},
            "annual_restated": False, "unit_suspect": True,
        })
    return sorted(out, key=lambda q: (q["fiscal_year"], q["fiscal_q"]))


def _annual_restated(fq: int, rev: dict | None, q3: dict | None) -> bool:
    """Whether a computed Q4's revenue cannot be had because the annual total
    is below the Q3 cumulative on the same basis: the annual report restated
    the year (a business sold or split off and moved to discontinued
    operations, a changed revenue definition). The data layer stores that Q4
    revenue empty (data.dart.financials.derive_q4, docs/ui.md 8.144); a file
    not yet migrated still has it negative. The tab marks the empty bar
    "연간 재작성" (docs/ui.md 8.145)."""
    if fq != 4 or not rev or not rev.get("derived") or not q3:
        return False
    annual, cum = rev.get("value_ytd"), q3.get("value_ytd")
    if annual is None or cum is None or not same_basis(rev, q3):
        return False
    return cum > annual


def same_basis(a: dict, b: dict) -> bool:
    """Whether two rows may be added or compared: the same reporting currency
    and the same statement kind (consolidated / separate). The data layer
    applies this to YoY / QoQ; the tab's own sums and annual comparisons must
    too (review_codex 2 P2)."""
    return (a.get("currency") or "KRW") == (b.get("currency") or "KRW") and a.get("fs_div") == b.get("fs_div")


def _quarter_before(key: tuple[int, int], n: int) -> tuple[int, int]:
    idx = key[0] * 4 + key[1] - 1 - n
    return idx // 4, idx % 4 + 1


# Neutral on the rule: a period is put aside by the bracket, the ceiling or the
# median rule (data.dart.financials; code review fable 2026-12-15 DART 5).
# Functions: services are not reloaded by the desktop's language switch (the constants
# below are the language at import, kept for the tests that name them).
def unit_suspect_tip() -> str:
    return tr("단위 오류 의심: 보고서 금액이 앞뒤 분기 · 회사의 평소 규모와 크게 달라 저장하지 않음",
              "unit error suspected: the report's amounts are far off the quarters around it and the "
              "company's usual size, not stored")


def q3_unit_suspect_tip() -> str:
    return tr("3분기 보고서가 단위 오류 의심으로 저장되지 않아 4분기를 계산할 수 없음",
              "the Q3 report was not stored (unit error suspected), so there is no Q4")


UNIT_SUSPECT_TIP = unit_suspect_tip()
Q3_UNIT_SUSPECT_TIP = q3_unit_suspect_tip()


def derived_issue(r: dict) -> str | None:
    """Why a computed quarter's figures are doubtful, or None (docs/ui.md 8.125).

    A computed quarter (Q4 = annual - Q3 cumulative, or another subtraction;
    ``derived``) is as good as a reported one when the two filings agree --
    data.dart.financials.derive_q4 subtracts only the same statement kind and
    currency -- so the chart draws it like the others. It stays hatched when
    it rests on a Q3 corrected after the annual report (``lookahead``) or when
    its revenue comes out negative (the annual total below the Q3 cumulative:
    the two filings do not fit together)."""
    if r.get("unit_suspect"):
        return unit_suspect_tip()
    if r.get("q3_unit_suspect"):
        return q3_unit_suspect_tip()
    if not r.get("derived"):
        return None
    if r.get("lookahead"):
        return tr("사업보고서 이후 정정된 3분기로 계산", "computed from a Q3 corrected after the annual report")
    if r.get("annual_restated"):
        return tr("연간 재작성: 연간 매출 < 3분기 누적이라 4분기 매출 · 이익을 계산할 수 없음",
                  "annual restated: the annual revenue is below the Q3 cumulative, so there is no Q4 revenue "
                  "or profit")
    if r.get("revenue") is not None and r["revenue"] < 0:
        return tr("계산 매출이 음수 (연간 < 3분기 누적)", "computed revenue is negative (annual < Q3 cumulative)")
    return None


def kpis(quarters: list[dict]) -> dict:
    """The four cards' numbers from quarter_rows. The trailing-four-quarter
    revenue needs the four *consecutive* fiscal quarters ending at the latest
    one, all with a revenue on the same basis -- with a quarter missing (an
    initial load under way, one filing failed) there is no sum, rather than a
    sum of whatever four rows come last; the comparison likewise needs the
    four quarters before them (review_codex 2 P2)."""
    if not quarters:
        return {}
    last = quarters[-1]
    by = {(q["fiscal_year"], q["fiscal_q"]): q for q in quarters}
    key = (last["fiscal_year"], last["fiscal_q"])
    ago = by.get((last["fiscal_year"] - 1, last["fiscal_q"]))
    margin_change = None
    if last["op_margin"] is not None and ago and ago["op_margin"] is not None and same_basis(ago, last):
        margin_change = last["op_margin"] - ago["op_margin"]

    def window(start: int):
        rows = [by.get(_quarter_before(key, start + i)) for i in range(4)]
        if all(r is not None and r["revenue"] is not None and same_basis(r, last) for r in rows):
            return sum(r["revenue"] for r in rows)
        return None
    ttm, ttm_prev = window(0), window(4)
    return {"quarter": key, "last": last, "margin_change": margin_change, "ttm": ttm,
            "ttm_growth": growth(ttm, ttm_prev) if ttm is not None else None}


def annual_rows(quarters: list[dict]) -> list[dict]:
    """One row per fiscal year, oldest first. A year with its Q4 uses the
    annual cumulative; the year in progress its cumulative to the latest
    quarter (``partial_q``), compared with the same cumulative a year before."""
    by_year: dict = {}
    for q in quarters:
        by_year.setdefault(q["fiscal_year"], []).append(q)
    at = {(q["fiscal_year"], q["fiscal_q"]): q for q in quarters}
    out = []
    for fy in sorted(by_year):
        last = max(by_year[fy], key=lambda q: q["fiscal_q"])
        vals = {k: last["ytd"].get(k) for k in ("revenue", "op_income", "net_income")}
        # The same cumulative a year before, only on the same currency and statement kind.
        before = at.get((fy - 1, last["fiscal_q"]))
        changed = before is not None and not same_basis(before, last)
        prev = before["ytd"] if (before is not None and not changed) else {}
        out.append({
            "fiscal_year": fy, "partial_q": None if last["fiscal_q"] == 4 else last["fiscal_q"],
            "revenue": vals["revenue"], "op_income": vals["op_income"], "net_income": vals["net_income"],
            "revenue_yoy": growth(vals["revenue"], prev.get("revenue")),
            "op_yoy": growth(vals["op_income"], prev.get("op_income")),
            "net_yoy": growth(vals["net_income"], prev.get("net_income")),
            "op_margin": (vals["op_income"] / vals["revenue"]) if (vals["op_income"] is not None
                                                                  and vals["revenue"]) else None,
            "turn": _turn(vals["op_income"], prev.get("op_income")),
            "rcept_dt": last["rcept_dt"], "derived": False, "corrected": last["corrected"],
            "unit_suspect": bool(last.get("unit_suspect")),
            "currency": last["currency"], "fs_div": last["fs_div"], "basis_changed": changed,
        })
    return out


def _turn(cur, prev):
    if cur is None or prev is None:
        return None
    if prev <= 0 < cur:
        return "turn_profit"
    if prev > 0 >= cur:
        return "turn_loss"
    if prev <= 0 and cur <= 0:
        return "loss_continued"
    return None


def _display_name(raw: str) -> str:
    """A segment name without note marks: "차량(*1)" -> "차량"; a long list of
    products ("설화수,헤라,아이오페,...") shows its first two and 등."""
    import re
    name = re.sub(r"\s*\(\*\d*\)$", "", raw or "").strip()
    parts = [p for p in re.split(r"\s*,\s*", name) if p]
    if len(name) > 16 and len(parts) > 2:
        name = ",".join(parts[:2]) + " 등"
    return name


def segment_levels(data: dict) -> list[str]:
    """The breakdowns a company has: "product" (the business section's product
    table) first, then "segment"."""
    have = {r.get("level") or "segment" for r in data.get("segments") or []
            if not str(r.get("segment_code") or "").startswith("_")}
    return [lv for lv in ("product", "segment") if lv in have]


def _col_key(col: dict) -> tuple:
    return col["fiscal_year"], col["fiscal_q"]


class _SegmentPeriods:
    """One breakdown level's segment rows by period, with the rules of
    segment_view's docstring for which periods are verified and which two
    periods may be joined (added, subtracted, compared)."""

    def __init__(self, data: dict, level: str):
        self.level = level
        all_rows = [r for r in data.get("segments") or [] if (r.get("level") or "segment") == level]
        rows = [r for r in all_rows if not str(r.get("segment_code") or "").startswith("_")]
        adjust: dict = {}
        for r in all_rows:
            code = str(r.get("segment_code") or "")
            # A product table's residual is the lines it leaves out, not an elimination.
            if (code.startswith("_") and r.get("revenue") is not None
                    and not (level == "product" and code == "_residual")):
                adjust[_key(r)] = adjust.get(_key(r), 0.0) + r["revenue"]
        self.by_period: dict = {}
        for r in rows:
            self.by_period.setdefault(_key(r), []).append(r)
        self.revenue = {_key(r): r for r in data.get("rows") or [] if r.get("metric") == "revenue"}
        self.meta = self._build_meta(data.get("segment_status") or {}, adjust)

    def _build_meta(self, status: dict, adjust: dict) -> dict:
        meta: dict = {}
        for (fy, fq), recs in self.by_period.items():
            st = status.get((fy, fq), (recs[0]["check_status"], recs[0]["source"]))
            seg_sum = sum(r["revenue"] for r in recs if r["revenue"] and r["revenue"] > 0)
            # Segments reported gross (before intersegment eliminations, which come as
            # adjustment rows) are not comparable with external-revenue segments: a
            # company whose source changes (Hyundai: the note's net table, then
            # XBRL's gross one) would show growth that is only the change of basis.
            gross = abs(adjust.get((fy, fq), 0.0)) > 0.01 * seg_sum if seg_sum else False
            if self.level == "product":             # the period's status is the segment reading's
                st = ("ok", recs[0]["source"])
            verified = recs[0].get("check_status") == "ok" and recs[0]["basis"] in ("q", "ytd")
            if recs[0].get("check_status") == "ok" and recs[0]["basis"] is None and st[0] == "ok":
                st = ("basis_unknown", st[1])
            meta[(fy, fq)] = {"basis": recs[0]["basis"], "gross": gross, "status": st[0],
                              "source": st[1] or recs[0]["source"], "level": self.level, "verified": verified,
                              "axis": recs[0].get("axis")}
        return meta

    def blank_meta(self) -> dict:
        return {"basis": None, "gross": False, "status": None, "source": None, "level": self.level,
                "verified": False, "axis": None}

    def raw(self, key, code):
        v = [r["revenue"] for r in self.by_period.get(key, [])
             if r["segment_code"] == code and r["revenue"] is not None]
        return sum(v) if v else None

    def statement(self, key):
        """(fs_div, currency) of the period's revenue row, None for one not known."""
        r = self.revenue.get(key) or {}
        return r.get("fs_div"), r.get("currency")

    def same(self, a, b) -> bool:
        """Whether two periods' amounts can be added or subtracted: the same
        level, breakdown axis (review_agy 2 P1) and gross / net basis, and the
        statements they were checked against of the same kind (consolidated /
        separate) and currency (review_agy P1-7) -- where both periods say."""
        ma, mb = self.meta.get(a), self.meta.get(b)
        if not (ma and mb) or ma["gross"] != mb["gross"] or ma["level"] != mb["level"]:
            return False
        if ma["axis"] and mb["axis"] and ma["axis"] != mb["axis"]:
            return False
        return all(x is None or y is None or x == y for x, y in zip(self.statement(a), self.statement(b)))

    def verified(self, key) -> bool:
        return key in self.meta and self.meta[key]["verified"]

    def codes(self, key) -> frozenset:
        """The segment codes `key` lists (adjustment rows left out)."""
        return frozenset(r["segment_code"] for r in self.by_period.get(key, []))

    def _ytd_before(self, key, code):
        """The verified cumulative to the quarter before `key`, None when the
        two periods cannot be joined -- also when they list different segments:
        a later report that regroups its lines made cumulative minus cumulative
        a figure no segment had (유진로봇 2024 Q4: 66억 of a 19억 quarter, another
        line -50억; review fable 2026-12-13 dart #1), and a new line had none."""
        prev = (key[0], key[1] - 1)
        if not self.same(prev, key) or self.codes(prev) != self.codes(key):
            return None
        return self.ytd_checked(prev, code)

    def ytd_checked(self, key, code):
        """The cumulative amount to `key` from verified periods only (a 3-month
        figure added to the cumulative before it); None when one is not."""
        if not self.verified(key):
            return None
        v = self.raw(key, code)
        if v is None or self.meta[key]["basis"] == "ytd" or key[1] == 1:
            return v
        p = self._ytd_before(key, code)
        return None if p is None else p + v

    def quarter_checked(self, key, code):
        """The quarter's own amount from verified periods only (a cumulative
        minus the cumulative before it)."""
        if not self.verified(key):
            return None
        v = self.raw(key, code)
        if v is None or self.meta[key]["basis"] == "q" or key[1] == 1:
            return v
        p = self._ytd_before(key, code)
        return None if p is None else v - p

    def ytd(self, key, code):
        """The annual view's cell: an unverified period as disclosed."""
        return self.ytd_checked(key, code) if self.verified(key) else self.raw(key, code)

    def quarter(self, key, code):
        """The quarterly view's cell: an unverified amount only for a first
        quarter (whatever its basis, it is that quarter's); later in the year
        its basis is unknown, so it is no quarter amount."""
        if key not in self.meta:
            return None
        if not self.verified(key):
            return self.raw(key, code) if key[1] == 1 else None
        return self.quarter_checked(key, code)

    def value(self, key, code, mode: str):
        return self.quarter(key, code) if mode == "q" else self.ytd(key, code)      # annual: the cumulative


def _period_label(fy: int, fq: int, mode: str) -> str:
    if mode == "q":
        return tr(f"{fy} {fq}Q", f"{fy} Q{fq}")
    return str(fy) if fq == 4 else tr(f"{fy} {fq}Q누적", f"{fy} Q{fq} YTD")


def _segment_columns(p: _SegmentPeriods, mode: str, keys: list | None, max_years: int, max_quarters: int) -> list:
    """segment_view's columns: the given periods, else the periods with data."""
    if keys is not None:
        return [{"fiscal_year": fy, "fiscal_q": fq, "label": _period_label(fy, fq, mode),
                 "partial": mode != "q" and fq != 4, **(p.meta.get((fy, fq)) or p.blank_meta())}
                for fy, fq in keys]
    if mode == "q":
        # Quarters with an amount: an annual report whose Q3 was not collected
        # (quarterly segments: the last two fiscal years) cannot be split.
        keys = [k for k in sorted(p.by_period)
                if any(p.quarter(k, r["segment_code"]) is not None for r in p.by_period[k])][-max_quarters:]
        return [{"fiscal_year": fy, "fiscal_q": fq, "label": _period_label(fy, fq, mode), "partial": False,
                 **p.meta[(fy, fq)]} for fy, fq in keys]
    years: dict = {}
    for (fy, fq) in p.by_period:               # the annual report, else the newest quarter of the year
        years[fy] = max(years.get(fy, 0), fq)
    return [{"fiscal_year": fy, "fiscal_q": years[fy], "label": _period_label(fy, years[fy], mode),
             "partial": years[fy] != 4, **p.meta[(fy, years[fy])]} for fy in sorted(years)[-max_years:]]


def _segment_yoy(p: _SegmentPeriods, cols: list, values: list, code, mode: str) -> list:
    yoy = []
    for i, c in enumerate(cols):
        key = _col_key(c)
        if mode == "q":
            ago = (key[0] - 1, key[1])
            yoy.append(growth(p.quarter_checked(key, code), p.quarter_checked(ago, code))
                       if p.same(ago, key) else None)
            continue
        prev = cols[i - 1] if i else None
        # Exactly the year before: with a year missing in between, the change
        # over two years is not a year-on-year figure (review_codex 2 P2).
        comparable = (prev is not None and prev["verified"] and c["verified"]
                      and prev["fiscal_q"] == 4 and c["fiscal_q"] == 4
                      and prev["basis"] == c["basis"] and p.same((prev["fiscal_year"], 4), key)
                      and prev["fiscal_year"] == c["fiscal_year"] - 1)
        yoy.append(growth(values[i], values[i - 1]) if comparable else None)
    return yoy


def _segment_cagr(p: _SegmentPeriods, cols: list, values: list):
    """CAGR to the newest full-year column (review_agy 2 P2): the end year
    is fixed first, then the run of verified years on one basis, axis and
    statement that ends there. A year that is missing, unverified or on
    another basis ends the run -- the end year itself gives no CAGR
    then, rather than an older stretch shown as if it were current."""
    full = []
    for c, v in reversed(list(zip(cols, values))):
        if c["fiscal_q"] != 4:
            continue                           # the year in progress is no year
        if v is None or not c["verified"]:
            break
        if full and (not p.same((c["fiscal_year"], 4), (full[-1][0], 4))
                     or c["fiscal_year"] != full[-1][0] - 1):
            break
        full.append((c["fiscal_year"], v))
    full.reverse()
    # A start of zero or less has no growth rate; an end of zero is -100 %.
    if len(full) >= 2 and full[0][1] > 0 and full[-1][1] >= 0:
        return (full[-1][1] / full[0][1]) ** (1 / (full[-1][0] - full[0][0])) - 1
    return None


def _add_shares(p: _SegmentPeriods, cols: list, segs: list, mode: str) -> None:
    """Each segment's share of the company's revenue for the period (the
    income statement's), else of the segments' sum."""
    for i, c in enumerate(cols):
        rev = p.revenue.get(_col_key(c))
        whole = None
        if rev is not None:
            whole = rev.get("value_q") if mode == "q" else rev.get("value_ytd")
        if not whole or whole <= 0:
            whole = sum(s["values"][i] for s in segs if s["values"][i] and s["values"][i] > 0)
        for s in segs:
            v = s["values"][i]
            s.setdefault("shares", []).append((v / whole) if (v and v > 0 and whole) else None)


def segment_view(data: dict, max_years: int = 6, mode: str = "y", max_quarters: int = 8,
                 level: str | None = None, keys: list | None = None) -> dict:
    """Segment revenue per period (see the module docstring):
    {"columns": [{"fiscal_year", "fiscal_q", "label", "basis", "gross", "partial", "status", "source",
                  "verified", "axis"}],
     "segments": [{"code", "name", "values": [..], "yoy": [..], "shares": [..], "cagr"}],
     "notes": [...], "currency", "mode", "level", "levels"}.

    ``keys``: the (fiscal_year, fiscal_q) of every column, given by the tab
    so the segment chart and table have the results' periods slot for slot
    (user direction 2026-11-27: one 실적 card); a period without segment data
    is an empty column. Without it the columns are the periods that have data.

    ``level``: "product" or "segment" -- one breakdown for every column, so a
    line's trend is never broken by a year read from another table; by default
    the product breakdown where there is one (user direction 2026-11-27).

    ``mode`` "y": the annual reports, plus the newest period of a year that has
    no annual report yet (``partial``). "q": one column per fiscal quarter, the
    quarter's own amount -- a cumulative figure minus the one before it in the
    same year, on the same breakdown and basis (user direction 2026-11-27: the
    business section lists cumulative amounts) -- with YoY against the same
    quarter a year earlier. ``shares`` are of the company's revenue for the
    period (the income statement's), else of the segments' sum.

    Only a period whose rows passed the check against revenue (``check_status``
    "ok") on a known basis ("q" / "ytd") is ``verified`` and enters a
    calculation -- the quarter split, a cumulative sum, YoY, CAGR. An
    unverified amount is shown as disclosed in its own column (the annual
    view, and a first quarter in the quarterly view) and nothing is derived
    from it: with Q1 unverified and the half year verified, the half-year
    cumulative shows and Q2 alone stays empty (review_codex 5 P1).

    review_agy 2 (2026-11-27): a column also carries its ``axis`` (what the
    rows are: segment / product / region / sales_type / unknown; None for rows
    stored before the column existed) and two periods are joined -- the
    quarter split, YoY, CAGR -- only on the same axis, so a year of regions is
    never compared with a year of business segments under a shared "기타". A
    period whose rows reconcile but whose basis is not settled (basis None,
    status "ok") gets the column status "basis_unknown" and is unverified.
    The CAGR is fixed to the newest full-year column: the run of verified
    years on one basis that ends there; an end of 0 is -100 %, an end that is
    missing or unverified gives none -- an older stretch is never shown as if
    it reached the newest year."""
    levels = segment_levels(data)
    if level not in levels:
        level = levels[0] if levels else "segment"
    p = _SegmentPeriods(data, level)
    cols = _segment_columns(p, mode, keys, max_years, max_quarters)

    # Codes ordered by the newest column's revenue; the newest raw name names a code.
    names: dict = {}
    for c in cols:
        for r in p.by_period.get(_col_key(c), []):
            names[r["segment_code"]] = _display_name(r["segment_raw"])
    with_data = [c for c in cols if any(p.value(_col_key(c), code, mode) is not None for code in names)]
    last = with_data[-1] if with_data else None
    last_vals = {code: (p.value(_col_key(last), code, mode) or 0) for code in names} if last else {}
    segs = []
    for code in sorted(names, key=lambda k: (-last_vals.get(k, 0), names[k])):
        values = [p.value(_col_key(c), code, mode) for c in cols]
        segs.append({"code": code, "name": names[code], "values": values,
                     "yoy": _segment_yoy(p, cols, values, code, mode),
                     "cagr": None if mode == "q" else _segment_cagr(p, cols, values)})
    _add_shares(p, cols, segs, mode)
    notes = [("map", u) for u in data.get("user_maps") or []]
    notes += [("unmatched", u) for u in data.get("unmatched") or [] if (u.get("level") or "segment") == level]
    currency = (data.get("rows") or [{}])[-1].get("currency") if data.get("rows") else "KRW"
    return {"columns": cols, "segments": segs, "notes": notes, "currency": currency or "KRW", "mode": mode,
            "level": level, "levels": levels, "has_values": bool(with_data)}


def basis_report(quarters: list[dict]) -> dict:
    """The header chips: the newest report (year, quarter, receipt date,
    consolidated or separate) and the span of quarters shown."""
    if not quarters:
        return {}
    last, first = quarters[-1], quarters[0]
    return {"fiscal_year": last["fiscal_year"], "fiscal_q": last["fiscal_q"], "rcept_dt": last["rcept_dt"],
            "fs_div": last["fs_div"], "first": (first["fiscal_year"], first["fiscal_q"]),
            "currency": last["currency"]}
