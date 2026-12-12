"""Shared name patterns and name helpers of the segment readers (data.dart.segments).

Part of data.dart.segments; the package docstring describes the whole reader."""
from __future__ import annotations

import html
import re

from data.dart import documents as docs

TOLERANCE = 0.01                 # plan 5-3

# A table total may reconcile through a residual (segments shown gross, "기타"
# not shown: Samsung 2021, 7 %), but not a large one -- that is a misread
# (a revenue caption taken for a segment, cancelled by the residual).
MAX_RESIDUAL_SHARE = 0.15
_GEO = ("국내", "한국", "대한민국", "내수", "수출", "해외", "북미", "미국", "미주", "유럽", "구주", "아시아", "중국",
        "일본", "베트남", "인도", "중남미", "남미", "중동", "아프리카", "오세아니아", "호주", "캐나다", "멕시코",
        "브라질", "독일", "러시아", "기타지역", "기타국가", "아태", "동남아", "아메리카", "북중미", "대양주", "국외",
        "외국", "본사소재지", "대만", "홍콩", "싱가포르", "말레이시아", "태국", "영국", "프랑스", "튀르키예", "터키",
        "폴란드", "헝가리", "EMEA", "APAC")

# "기타" among regions is the rest of the world: it says nothing either way.
_REST_NAME = re.compile(r"^(기타|그외|기타\(\*?\d*\))$")

# A table's own word for what it lists: a "지역" / "국가" axis label over the rows
# or columns, or the caption before it ("지역별 매출액 정보는 다음과 같습니다").
_REGION_LABEL = re.compile(r"^(지역|국가|소재지)(별|부문)?(구분|정보|매출액?)?$")
_CTX_REGION = re.compile(r"(지역|국가|소재지)(별|부문별?)[^.]{0,20}(매출|수익|정보|내역|현황)")
_ADJ_MEMBERS = ("EliminationOfIntersegmentAmountsMember", "MaterialReconcilingItemsMember",
                "UnallocatedAmountsMember", "CorporateMember", "ReconcilingItemsMember")

# IFRS's "all other segments": the businesses below the reporting thresholds,
# a segment of its own ("기타"), not a subtotal (review_agy P0-1: KT, CJ).
_OTHER_MEMBER = "AllOtherSegmentsMember"
_OTHER_NAME = "기타"
# The consolidated amount after eliminations also goes by "연결후금액", "연결조정후",
# "연결장부가액", "공시재무제표", "연결기업", "부문계", "차감계", "전체"... (docs/ui.md
# 8.93: read as a segment, each doubled the sum); a footnote mark "(주1)" may follow.
_TOTAL = re.compile(r"^((합계|총계|소계|계|연결|연결계|총합계|연결합계|매출합계|부문합계|조정후금액|연결재무제표금액|"
                    r"(기업)?전체총계|연결후금액|연결조정후(금액)?|조정후|연결장부가액|공시재무제표(금액)?|연결재무제표|"
                    r"연결기업|부문계|차감계|계속(사업|영업)소계|전체)(\((\*|주)?\d*\))?)+$")
_PERIOD = re.compile(r"^(3개월|6개월|9개월|12개월|누적|당기|전기|당분기|전분기|당반기|전반기|당기말|전기말|당분기말|전분기말|"
                     r"누적기간|제\d+(\(당\)|\(전\))?기.*|\d{4}년.*|\d{4}[.\-/]\d{1,2}([.\-/]\d{1,2})?\.?|\d{4}|"
                     r"FY\d{2,4}|\d{1,2}Q\d{2,4})$")
_ADJ_NAMES = {"EliminationOfIntersegmentAmountsMember": "부문간 내부거래 제거",
              "MaterialReconcilingItemsMember": "조정 항목", "UnallocatedAmountsMember": "미배분",
              "CorporateMember": "본사·공통", "ReconcilingItemsMember": "조정 항목"}


def _is_revenue_caption(name: str) -> bool:
    n = (name or "").replace(" ", "")
    return n in ("매출액", "매출", "수익", "영업수익", "수익(매출액)", "순매출액", "총매출액") or         bool(_EXTERNAL.search(n) and _REVENUE_LABEL.search(n))


def is_total(name: str) -> bool:
    """A total row / column: "합계", "계(*)", "제품과용역합계", "기업 전체 총계"..."""
    n = (name or "").replace(" ", "")
    return bool(_TOTAL.match(n)) or n.endswith(("합계", "총계"))


_ADJ = re.compile(r"(연결조정|조정|내부거래|제거|상계|부문간|내부매출|연결제거)")
_EXTERNAL = re.compile(r"(외부|순매출)")         # the external-sales row or column first ("외부매출", 기아 "순매출액")
_INTERNAL = re.compile(r"(내부|부문간|부문사이)")
_REVENUE_LABEL = re.compile(r"(매출|수익|영업수익)")

# A label with "수익" that is no revenue line: costs, ratios, profit, balance-sheet
# accounts (미수수익, 선수수익, 이연수익), finance and other income (review_agy P0-3;
# "매출액 및 기타수익" is LG에너지솔루션's revenue line, so not after "및").
_NOT_REVENUE = re.compile(r"(원가|비율|구성비|%|이익|손익|손실|비용|자산|부채|상각|법인세|이자|취득|투자|감가|채권|증감|"
                          r"미수|선수|이연|충당|금융수익|(?<!및)기타수익|배당금수익|외환|평가)")

# A point in time ("당분기말", "기말"): a balance, never a period's revenue. Only a
# header label that is nothing but the instant -- the business section heads its
# revenue columns "제16기 3분기말(2026년 9월말) 매출액", which is the period.
_INSTANT = re.compile(r"^(([당전](기|분기|반기)|기|분기|반기|연|년)말(현재)?|기초|[당전]기초)$")
_OP_LABEL = re.compile(r"^(영업이익|영업손익|영업이익\(손실\)|영업손실|부문(영업)?(이익|손익))")
_SINGLE = re.compile(r"(단일\s*(의\s*)?(영업|보고|사업)?\s*부문|하나의\s*(영업|보고|사업)?\s*부문|보고\s*부문은\s*단일|"
                     r"단일\s*사업\s*부문|단일\s*영업\s*단위)")
_HEADING = re.compile(r"(영업\s*부문|부문\s*별\s*(정보|보고|공시)|부문\s*정보|보고\s*부문)")
_BLOCK = re.compile(r"<(TD|TE|TH|P|TITLE)\b[^>]*>(.*?)</\1>", re.S | re.I)
_RAW_HEADING = re.compile(r"(?:(?<=[>\s])\d{1,2}(?:\.\d{1,2})?\s*(?:<[^>]+>\s*)*\.?\s*(?:<[^>]+>\s*)*"
                          r"|\(\d\)\s*)(?:영업\s*부문|부문\s*별|부문\s*정보|보고\s*부문)(?!\s*별\s*(재고|보유))")
_AXIS_WORDS = {"영업부문", "보고부문", "부문", "구분", "지역", "제품과용역", "제품", "고객", "영업부문합계", "부문정보",
               "보고부문합계", "기업전체", "연결"}
_PRODUCT_CONTEXT = re.compile(r"(제품|품목|매출유형|상품|용역)[^.。]{0,15}(매출|수익)")
_NOTE_HEADING = re.compile(r"^(\d{1,2}(\.\d{1,2})?|[가-하]|\(\d\))[.)]?(영업부문|부문별|부문정보|보고부문|사업부문)")
_PRODUCT_WORDS = ("제품", "품목", "매출유형", "용역", "상품", "서비스", "구분별", "유형별")
_SPLIT = re.compile(r"\s+")

# What a table is about, told by its item names, its header and the caption or
# sentence before it (review_codex 5: adding up to revenue does not make a table
# a revenue breakdown -- an order book, a customer list and an expense table do too).
_COST_NAME = re.compile(r"(원가|비용|인건비|급여|상여|퇴직|복리후생|상각비|임차료|판매비|관리비|연구개발비|경상개발비|"
                        r"재고자산의변동|원재료|소모품)")
_ORDER_NAME = re.compile(r"(수주잔고|수주잔량|수주총액|수주액|기납품|계약잔액)")
_ROLL_NAME = re.compile(r"^(기초|기말|수주|증가|감소|증감)")
_CUSTOMER_NAME = re.compile(r"(주요고객|기타고객|고객[A-Z\d]|[A-Z]고객|매출처|거래처)")
_REVENUE_NAME = re.compile(r"(매출(?!원가|채권)|수익|판매)")
_ORDER_HEAD = re.compile(r"(수주|잔고|잔량|잔액|납품|납기|도급|완성공사)")
_CUSTOMER_HEAD = re.compile(r"(매출처|거래처|고객|판매처|납품처|발주처|수요처|공급처)")
_PRODUCT_HEAD = re.compile(r"(품목|제품|상품|서비스|용역|품명|유형|모델|차종|품종|공사|종류)")

# A text column describing the row's item, not naming items of its own.
_DESCRIPTION_HEAD = re.compile(r"(용도|특징|설명|비고|내용|상표|브랜드|기능|목표시장|수요|판매경로|소재지|회사)")
_SUBTOTAL = re.compile(r"(소계|부문계)$")
_CUSTOMER_AXIS = re.compile(r"(고객|매출처|거래처)(합계|총계)")
_CTX_SECTION = re.compile(r"매출(실적)?및수주(상황|현황)?|&cr;")
_CTX_ORDER = re.compile(r"(수주|잔고|잔량|납기|도급)")
_CTX_REVENUE = re.compile(r"(매출(?!처|원가|채권)|수익|판매실적)")
_CTX_CUSTOMER = re.compile(r"(주요\d*대?(매출처|거래처|고객|판매처|납품처)|(매출처|거래처|판매처|납품처|수요처)(별|명)|고객별)")
_CTX_COST = re.compile(r"(원가|비용|판매비|관리비|상각|급여|인건비|매입|원재료|생산실적|생산능력|가동률|가격|단가)")
_CTX_PRODUCT = re.compile(r"(제품|품목|상품|서비스|용역|사업|부문|유형|브랜드|상표|품종|차종)")
_FOOTNOTE = re.compile(r"^(※|\*|\(\*|주\d*\)|\(주\d*\)|\[주)")

# Period marks of a header label or a short caption ("전기", "제19(전)기", "당분기 3개월").
# ("전기" also starts 전기전자 / 전기차: it needs a period-like continuation.)
_PREV_MARK = re.compile(r"\(전\)|(?:^|[^가-힣]|\d기)전(?:분기|반기|기(?=말|누적|누계|매출|금액|수익|실적|$|[^가-힣]))"
                        r"|전년(?:동기|도)?|직전")
_CUR_MARK = re.compile(r"\(당\)|(?:^|[^가-힣]|\d기)당(?:분기|반기|기(?=말|누적|누계|매출|금액|수익|실적|$|[^가-힣]))")
_TERM = re.compile(r"제(\d+)(?:\([당전]\))?기")
_YEAR = re.compile(r"(?<!\d)((?:19|20)\d\d)(?!\d)")


_ITEM_NO = re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩIVX\d]+[.)]")
_NOTE_MARK = re.compile(r"\((주|주석|\*|Note)[^)]*\)|\(\*\d*\)|\*\d*$")
_TAIL_REMARK = re.compile(r"\([^)]*\)$")
_SEGMENT_WORD = re.compile(r",(영업|보고)?부문$")


def normalise(name: str) -> str:
    """The draft segment_code of a reported name: no spaces, item numbers,
    note marks, a trailing "부문" / "사업부문" / "사업부" / "사업" (so "CE부문",
    "CE 부문" and "CE사업부" agree) or parenthesised remarks."""
    n = _SPLIT.sub("", html.unescape(docs.LINE_BREAK.sub(" ", name or "")))
    n = _ITEM_NO.sub("", n)
    n = _NOTE_MARK.sub("", n)
    n = _TAIL_REMARK.sub("", n)
    n = _SEGMENT_WORD.sub("", n)          # "기타, 영업부문" (an XBRL label) is "기타"
    for suffix in ("사업부문", "사업본부", "사업부", "부문", "사업"):
        if len(n) > len(suffix) and n.endswith(suffix):
            n = n[: -len(suffix)]
            break
    return n or docs.LINE_BREAK.sub(" ", name or "").strip()


def _clean(name: str) -> str:
    return docs._text(name)


# Kinds of sale ("제ㆍ상품", "용역 및 기타매출", "제품(화장품)") and sales channels
# ("직접판매 / 간접판매"): a breakdown by kind, not by business line. Names are
# split on , ㆍ · / 및 first, a parenthesised remark dropped.
# A name made of these words only ("상품제품기타", "용역및기타수수료", "배당금수익") is a kind.
# "재화의 판매 / 용역의 제공" (IFRS 15's wording of the same split) and the timing
# of recognition ("한 시점에 이전", "기간에 걸쳐 인식") are kinds too (review_agy 2 P1).
_KIND_WORDS = re.compile(r"(제품|상품|재화|용역|기타|서비스|매출액|매출|수익|공사|임대료|임대|로열티|수수료|배당금|배당|"
                         r"브랜드사용료|사용료|이자|판매|제공|제|상|등|외|및|의|[,ㆍ·/&])")
_TIMING = re.compile(r"(한시점|일시점|시점에|기간에걸쳐|기간에걸친)")
_SALES_KINDS = {"제", "상", "제품", "상품", "용역", "기타", "서비스", "공사", "임대", "로열티", "수수료", "제품상품",
                "제품상품기타", "제품기타", "상품기타", "제상품", "제품외", "상품외", "직접판매", "간접판매", "직판",
                "대리점", "위탁판매", "온라인", "오프라인", "도매", "소매", "직수출", "로컬", "로컬수출"}
_BALANCE = re.compile(r"(잔액|차입금|부채비율|예금|현금성자산|사채|순부채|자본총계|부채총계|자산총계)")

# Accounts of a summary of results ("영업이익", "총자산", "당기순이익"): a table that
# lists them is no revenue breakdown even when two of them add up to the revenue
# (review_agy P0-2: 현대차 2023, 영업이익 + 총자산). Names of accounts only -- a
# business called "자산관리" or "투자" is left alone.
_ACCOUNT_NAME = re.compile(r"(총자산|총부채|총자본|자산합계|부채합계|자본합계|부채와자본|부채및자본|영업이익|영업손익|영업손실|"
                           r"순이익|순손익|순손실|법인세|감가상각|EBITDA|CAPEX|자본적지출)", re.I)
_ENTITY = re.compile(r"(㈜|\(주\)|주식회사|Co\.|Ltd|Inc\.?$|LLC|Corp|GmbH|B\.V\.|S\.A\.)", re.I)
