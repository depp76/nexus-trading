"""Which news titles of a stock are candidates for its major events (docs/news_llm_plan.md 4.1, 5.1).

Pure functions over titles (`id`, `at` aware KST, `outlet`, `title`, `codes`; data.news.kis_titles.Title):
rules drop generated and market-wide titles and those not about the company, similar titles of one week
are grouped, groups of no use to an investor (publicity, personnel lists, market columns, an affiliate's
news) are folded, and the most widely reported of the others are kept each week. Folded groups are not
lost: the news tab's 전체 shows them. Disclosures are kept beside them.
Prices play no part, so a missing or later price never changes what is chosen.
"""
from __future__ import annotations

import calendar
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
WEEK_GROUPS = 8              # article groups kept a week (plan 5.1, the pilot's starting value)
SIMILARITY = 0.4             # mean two-character Jaccard with a group's titles to join it (likewise)
SHOWN_TITLES = 3             # titles a group shows the model, and the evidence its numbers are checked on

# Names a title uses for a company besides its listed one. Only sure ones: a wrong alias brings in
# another company's news.
ALIASES = {"005930": ("삼전",), "000660": ("하이닉스",), "005380": ("현대자동차",), "000270": ("기아차",),
           "035420": ("네이버",), "005490": ("포스코홀딩스", "포스코"), "003670": ("포스코퓨처엠",),
           "047050": ("포스코인터내셔널",), "010950": ("에쓰오일", "에쓰-오일"), "066570": ("엘지전자",),
           "373220": ("LG엔솔", "엘지에너지솔루션"), "207940": ("삼바", "삼성바이오"),
           "012450": ("한화에어로",), "042660": ("한화오션",), "034020": ("두산에너빌",), "036570": ("NC소프트",),
           "018260": ("삼성SDS",), "298040": ("효성重",)}

# What the press calls affiliates the listing does not name so (unlisted ones, short forms). A holding
# company's title that names only one of them is the affiliate's news.
AFFILIATES = {"003550": ("LG CNS", "LGCNS", "LG AI연구원", "LG경영개발원"),
              "267250": ("HD현대重", "HD현대일렉", "HD현대로보틱스", "HD현대오일뱅크", "HD현대사이트솔루션", "HD현대삼호",
                         "HD현대베트남조선"),
              "034730": ("SK에코플랜트", "SK AX"), "006260": ("LS MnM",), "004800": ("효성重",),
              "207940": ("삼성바이오에피스",)}


@dataclass(frozen=True)
class Company:
    code: str
    name: str
    longer_names: tuple = ()     # other companies whose name contains this one's


@dataclass
class Group:
    """Titles of one story within one week."""
    titles: list                 # oldest first
    disclosure: bool
    folded: str = ""             # why the group is folded ("" = it is not)

    @property
    def first(self) -> datetime:
        return self.titles[0].at

    @property
    def latest(self) -> datetime:
        return self.titles[-1].at

    @property
    def outlets(self) -> list:
        return sorted({t.outlet for t in self.titles})

    @property
    def ids(self) -> set:
        return {t.id for t in self.titles}

    @property
    def shown(self) -> list:
        """The titles the model reads: the first, then the next ones worded differently."""
        out, keys = [], set()
        for t in self.titles:
            key = _wording(t.title)
            if key not in keys:
                keys.add(key)
                out.append(t)
        return out[:SHOWN_TITLES]


@dataclass
class Selection:
    groups: list = field(default_factory=list)        # the candidates, oldest first
    cut: list = field(default_factory=list)           # groups past the weekly number
    folded: list = field(default_factory=list)        # groups left out of the week's number, each with its reason
    dropped: dict = field(default_factory=dict)       # title id -> the rule that left it out
    total: int = 0

    def drop_counts(self) -> Counter:
        return Counter(self.dropped.values())


def company_of(code: str, names: dict, name: str = "") -> Company:
    """The company of `code` in the listing's `names` ({code: name}); `name` when it is not there."""
    own = names.get(code) or name or code
    return Company(code, own, tuple(sorted(n for n in set(names.values()) if own in n and n != own)))


def window_start(today: date) -> date:
    """The first day of the last three months ending `today`: 12-22 -> 09-23."""
    month = today.month - 3
    year = today.year if month > 0 else today.year - 1
    month = month if month > 0 else month + 12
    day = min(today.day, calendar.monthrange(year, month)[1])
    return date(year, month, day) + timedelta(days=1)


# ---- rules -----------------------------------------------------------------------------------

# A disclosure of these is news whatever else its title says: judged before every other rule.
_HALT = re.compile(r"매매\s*거래\s*(가\s*)?(정지|재개)|거래\s*(정지|재개)|상장\s*폐지|상장\s*적격성|관리\s*종목|정리\s*매매"
                   r"|불성실\s*공시|투자\s*위험\s*종목")
# A securities firm's own products (ETN, ELW): their notices, delisting included, say nothing of the firm.
_PRODUCT = re.compile(r"상장지수증권|주식워런트증권|(?<![A-Z])(ETN|ELW)(?![A-Z])")
# Exchange notices and routine filings.
_NOTICE = re.compile(r"투자\s*(주의|경고)|소수\s*(지점|계좌)|단일\s*계좌|단기\s*과열|공매도\s*과열|변동성\s*완화"
                     r"|소유\s*상황\s*보고|기업\s*설명회|주주\s*명부\s*폐쇄|가격\s*제한폭\s*확대")
# Titles a machine writes, or lists of many stocks.
_GENERATED = (
    # "A(012345) +3.5%, B +2.4%" and "A(012345) 상승폭 확대 +6.6%, 3거래일 연속 상승"
    ("등락률 나열", re.compile(r"[+\-−]\s?\d+(\.\d+)?\s*%\s*,.*[+\-−]\s?\d+(\.\d+)?|\(\d{6}\)\D{0,20}[+\-−]\s?\d+(\.\d+)?\s*%")),
    ("일정 · 지분 보고", re.compile(r"\[\s*IR\s*일정|소유\s*주식\s*수\s*(변동|\S*\s*(증가|감소))|특정\s*증권\s*등")),
    ("일정 · 지분 보고", re.compile(r"\[\s*오늘의\s*IR\s*\]")),
    ("순위 목록", re.compile(r"(상위|하위)\s*\d+\s*(개\s*)?종목|\d+\s*종목\s*(상위|하위)|[TtＴ][OoＯ][PpＰ]\s*\d+")),
    ("시세 문구", re.compile(r"(상승|하락|급등|급락|강세|약세|상승세|하락세|상승폭|하락폭|보합|반등|출발|마감)[^0-9]{0,12}"
                           r"[+\-−]\s?\d+(\.\d+)?\s*%\s*$|(소폭|현재가|장중)\s*(상승|하락)세?\s*[,+\-−]")),
    ("시황", re.compile(r"증시\s*(요약|일정|캘린더)|(마감|장중|개장|오전|오후)\s*시황|시황|장\s*마감\s*후|개장\s*전|오늘의\s*(증시|종목|공시)"
                      r"|(코스피|코스닥|증시|뉴욕증시)[^가-힣]*\s*(상승|하락|강세|약세|보합|혼조)?\s*(마감|출발)|주요\s*(공시|종목|뉴스)"
                      r"|테마주?\s*(상승|하락|강세|약세)|업종\s*(상승|하락|강세|약세)")),
    ("수급", re.compile(r"순\s*(매수|매도)|매매\s*동향|거래량|공매도|체결\s*강도|대차\s*잔고|프로그램\s*매")),
)
# An investor meeting's notice, unless the title says what happened.
_MEETING = re.compile(r"(?<![A-Z])NDR(?![A-Z])|Corp(orate|\.)?\s*Day|탐방\s*IR|기업\s*탐방|붐업\s*데이|Korea Premium Week"
                      r"|Samsung.*Conference|(경영\s*현황|사업\s*현황|사업\s*내용|회사\s*소개|업황)\s*설명\s*$", re.I)
_BROKER = re.compile(r"\(\d{6}\)\s*:|\[[^\]]*증권\s*데일리\s*\]|목표\s*주?가|투자\s*의견|매수\s*유지|비중\s*확대|커버리지|\[[^\]]*리포트[^\]]*\]|證"
                     r"|^\s*(iM|\S*증권)\s*[\"“'‘]|[-–]\s*(\S*증권|대신|키움|유안타|하나|한투|신한|메리츠|교보|상상인|흥국|미래에셋|KB|NH|DB|LS|iM|SK)\s*$")
# Price talk that is news only when it names what happened.
_PRICE_TALK = re.compile(r"특징주|신고가|신저가|52\s*주|상한가|하한가|급등|급락|강세|약세|상승세|하락세|투자\s*주의")
_EVENT_WORD = re.compile(r"실적|영업이익|매출|순이익|흑자|적자|수주|계약|공급|납품|인수|합병|분할|매각|지분|증자|감자|배당|자사주|소각"
                         r"|전환사채|승인|허가|임상|특허|출시|양산|개발|투자\s*(결정|유치|계획)|소송|제재|과징금|압수|수사|기소|파업|화재|사고"
                         r"|리콜|(가동|생산)\s*중단|사이버|해킹|공장|대표\s*(이사|선임|사임|교체)|사임|선임|경영권|상장|해지|철회")
# Publicity: gifts, donations, sponsorship, campaigns. A press release many outlets carry word for word, so
# the number of outlets says nothing about its weight. Look-behinds keep 중기부, 3분기부터 and 합성금속 out;
# 선물 is also a futures contract.
_PUBLICITY = re.compile(r"(?<!지수)(?<!지수 )(?<!주식)(?<!주식 )(?<!코스피)(?<!코스피 )(?<!코스닥)(?<!코스닥 )(?<!200)(?<!200 )"
                        r"(?<![가-힣])선물(?!\s*([·ㆍ,/&]?\s*옵션|거래|시장|지수|가격|매수|매도|만기|환|업|사(?![가-힣])))"
                        r"|(?<![가-힣])기부(?!채납)|기부금|억\s*원?\s*기부|(?<![가-힣])(성금|후원|연탄)|봉사|나눔|사회\s*공헌|헌혈"
                        r"|이웃\s*돕기|(취약|소외)\s*(계층|이웃)|장학(금|생|재단|사업)|김장\s*(김치|나눔|봉사|담그)|캠페인|공모전|경품")
# A certificate or prize for a building or for how the company is run (ESG, shared growth, brand ranking).
# What is judged has to be named: 인증 or 등급 alone is also a chip's qualification, an FDA clearance, a credit rating.
_AWARD = re.compile(r"(스마트\s*빌딩|(스마트|와이어드)\s*스코어|녹색\s*건축|제로\s*에너지\s*(건축|빌딩)|(?<![A-Z])LEED(?![A-Z]))"
                    r".{0,25}?(인증|등급|플래티넘|수상(?!한|\s*태양광))"
                    r"|((?<![A-Z])ESG(?![A-Z])|지속\s*가능\s*(경영|성)|동반\s*성장|가족\s*친화|고객\s*만족|소비자\s*중심\s*경영"
                    r"|브랜드\s*(평판|가치|파워|대상)).{0,25}?(인증|등급|최우수|1위|선정|수상(?!한|\s*태양광))", re.I)
# Financing, a credit rating or a rating lost is news.
_NO_AWARD = re.compile(r"채권|본드|펀드|ETF|대출|신용|하향|강등|하락|박탈|취소|탈락|미흡", re.I)
# Results as headlines shorten them.
_RESULTS = re.compile(r"영업익|순익|순손실|영업손실|수익성")
# A stock index taking a stock in or out moves its funds; the model reads it as market talk.
_INDEX = re.compile(r"편입|편출|MSCI|정기\s*변경|리밸런싱", re.IGNORECASE)
# Event words a consumer product's launch or a gift of goods has too.
_WEAK_EVENT = re.compile(r"출시|개발|공급(?!\s*(계약|부족|과잉|망))|상장(?!\s*(폐지|심사|예비|철회))")
# Trouble around a gift or a sponsorship is news.
_TROUBLE = re.compile(r"의혹|논란|검찰|경찰|고발|횡령|배임|뇌물|청탁|위반|노조|불매|참사|사망")

# Fixed columns on prices and several stocks, and the notices papers print as lists.
_COLUMN = re.compile(r"\[\s*(증시\s*키워드|업앤다운|(전날\s*)?애프터마켓|클릭\s*e종목|종목\s*NOW|이런국장\s*저런주식|바이오\s*맥짚기"
                     r"|급등락주\s*짚어보기|주식\s*초고수는\s*지금|캐리해볼까|내일장\s*리서치|부동산360|사볼까|\d*주요일정)\s*\]?", re.I)
_PERSONNEL = re.compile(r"\[\s*(인사|프로필|부고)\s*\]")
_BOARD = re.compile(r"\[\s*(게시판|포토)\s*\]")
# Personnel that is news: the head of the company or its owner's family.
_CHIEF = re.compile(r"대표|CEO|(?<!부)사장|회장|의장|오너|승진", re.I)

_PARTICLES = "이라며|이라고|에서는|에서|에게|으로|이라|까지|부터|보다|처럼|만의|이|가|은|는|을|를|의|와|과|에|도|로|및|측|만|서|發|발|株|주"


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("(주)", " ").replace("주식회사", " ")
    return " ".join(text.split()).casefold()


def names_company(title: str, company: Company) -> bool:
    """True when `title` names the company itself, not another whose name contains its name."""
    text = _norm(title)
    names = sorted({_norm(n) for n in (company.name, *ALIASES.get(company.code, ()))}, key=len, reverse=True)
    for longer in sorted({_norm(n) for n in company.longer_names} - set(names), key=len, reverse=True):
        text = text.replace(longer, "\0")
    for name in names:
        # A short or Latin name is a word of its own (LG, 한화, 안랩: not LG트윈스, 한화이글스); a longer
        # Korean one may run on (삼성전자노조).
        strict = len(name) <= 3 or name.isascii()
        tail = rf"(?=(?:{_PARTICLES})?(?:[^0-9a-z가-힣]|$))" if strict else ""
        if re.search(rf"(?<![0-9a-z가-힣]){re.escape(name)}{tail}", text):
            return True
    return False


def is_disclosure(title) -> bool:
    """An exchange disclosure among the titles (`거래소 공시`, `코스닥 공시`)."""
    return title.outlet.replace(" ", "").endswith("공시")


def drop_reason(title, company: Company) -> str:
    """The rule that leaves `title` out ("" keeps it)."""
    text = unicodedata.normalize("NFKC", title.title)
    named = names_company(text, company)
    if is_disclosure(title):
        if not named and tuple(title.codes) != (company.code,):
            return "공시 대상 불명"
        if _PRODUCT.search(text):               # before the halts: an ETN's delisting is not the firm's
            return "증권사 상품"
        if _HALT.search(text):
            return ""
        return "거래소 안내" if _NOTICE.search(text) else ""
    for label, rule in _GENERATED:
        # "... 상승 +20%" with an event in it is a headline, not a generated price line.
        if rule.search(text) and not (label == "시세 문구" and _EVENT_WORD.search(text)):
            return label
    if not named:
        return "회사명 없음"
    if _MEETING.search(text) and not _EVENT_WORD.search(text):
        return "일정 · 지분 보고"
    if title.outlet == "한국투자증권" or _BROKER.search(text):
        return "증권사 의견"
    if _PRICE_TALK.search(text) and not _EVENT_WORD.search(text):
        return "주가 문구"
    return ""


def is_publicity(title: str) -> bool:
    """A gift, donation, campaign, certificate or prize title that names no business event and no trouble."""
    text = unicodedata.normalize("NFKC", title)
    award = _AWARD.search(text) and not _NO_AWARD.search(text) and not _INDEX.search(text)
    return bool(_PUBLICITY.search(text) or award) and not names_event(text)


def names_event(title: str) -> bool:
    """True when `title` has a word of a business event or of trouble: publicity rules and the model's
    label never fold such a one."""
    text = unicodedata.normalize("NFKC", title)
    return bool(_EVENT_WORD.search(text) or _RESULTS.search(text) or _TROUBLE.search(text))


def _label_guard(title: str, company: Company) -> str:
    """What `title` lets the local LLM's label do: "strong" = nothing (it names an event), "weak" = fold it as
    publicity only (its event word may be a card's 출시), "" = anything. The company's own name is no event
    (IPARK현대산업개발)."""
    text = unicodedata.normalize("NFKC", title).replace(company.name, " ")
    if _INDEX.search(text) or names_event(_WEAK_EVENT.sub(" ", text)):
        return "strong"
    return "weak" if names_event(text) else ""


def is_open(title, company: Company) -> bool:
    """True for a title the rules neither drop, fold nor protect: the local LLM is asked about these."""
    return not (is_disclosure(title) or _label_guard(title.title, company) == "strong" or drop_reason(title, company)
                or fold_reason(title, company))


def fold_reason(title, company: Company) -> str:
    """Why an article title that passed the rules is still not worth the main list ("" = it is): shown in
    the news tab's 전체 only, so a wrong one is not lost."""
    text = unicodedata.normalize("NFKC", title.title)
    if _COLUMN.search(text):
        return "시황"
    if _PERSONNEL.search(text) and not _CHIEF.search(text):
        return "인사"
    if _BOARD.search(text):
        return "게시판"
    if is_publicity(text):
        return "홍보"
    others = AFFILIATES.get(company.code)
    if others and not names_company(text, replace(company, longer_names=(*company.longer_names, *others))):
        return "계열사"
    return ""


# What the local LLM's label folds a title as (llm/tasks/news_label.py; E and an unknown one fold nothing).
LABEL_FOLDS = {"N": "홍보", "O": "타사", "I": "IR", "B": "의견"}


def fold_group(group: Group, company: Company, labels: dict | None = None) -> str:
    """A group's reason: only when every one of its titles has one, since a single title may be the one that
    tells the contract. `labels`: {title id: the local LLM's label}, read where the rules have no answer."""
    if group.disclosure:
        return ""

    def reason(t) -> str:
        why, label = fold_reason(t, company), (labels or {}).get(t.id, "")
        if why or not label:
            return why
        guard = _label_guard(t.title, company)
        return "" if guard == "strong" or guard == "weak" and label != "N" else LABEL_FOLDS.get(label, "")
    reasons = [reason(t) for t in group.titles]
    return Counter(reasons).most_common(1)[0][0] if all(reasons) else ""


# ---- groups ----------------------------------------------------------------------------------

_TAG = re.compile(r"\[[^\]]*\]|<[^>]*>|【[^】]*】")
# Titles that differ in one of these tell different stages of a story: never one group.
_STATE = re.compile(r"해지|취소|철회|정정|무산|해제|재개|부인|\d\s*분기|상반기|하반기|\d+\s*차(?![가-힣])")


def squeeze(text: str) -> str:
    """The letters and digits of `text` alone: the same for one title typed or saved differently."""
    return re.sub(r"[^0-9a-z가-힣一-龥%]", "", _norm(text))


def _wording(text: str) -> str:
    """squeeze that keeps what changes a number: -5% is not +5%, 1.5% is not 15%."""
    text = re.sub(r"[^0-9a-z가-힣一-龥%.+\-▲△▼]", "", _norm(text).replace("−", "-").replace("–", "-"))
    return re.sub(r"(?<!\d)\.|\.(?!\d)|[+\-](?!\d[\d.]*%)", "", text)


def shape(title: str, names=()) -> tuple:
    """(the state words, the two-character pieces) of `title` without the company's `names`."""
    text = _norm(title)
    state = frozenset(re.sub(r"\s", "", m) for m in _STATE.findall(text))
    body = _TAG.sub(" ", text)
    for name in names:
        body = body.replace(_norm(name), " ")
    body = squeeze(body) or squeeze(text)
    return state, frozenset(body[i:i + 2] for i in range(max(1, len(body) - 1)))


def alike(a: frozenset, b: frozenset) -> float:
    shared = len(a & b)
    return shared / (len(a) + len(b) - shared) if shared else 0.0


def _written(text: str) -> tuple:
    """(the number, the size of its last digit that says something): 4.27 -> .01, 2,400 -> 100, 100 -> 10."""
    text = text.replace(",", "")
    if "." in text:
        return float(text), 10.0 ** -len(text.partition(".")[2])
    zeros = len(text) - len(text.rstrip("0"))
    return float(text), 10.0 ** max(0, min(zeros, len(text) - 2))


_AMOUNT = re.compile(r"(?P<minus>[-△]\s?)?(?=\d)(?:(?P<jo>\d[\d,]*(?:\.\d+)?)\s*조\s*)?"
                     r"(?:(?:(?P<thousand>\d+(?:\.\d+)?)\s*천\s*)?(?:(?P<hundred>\d)\s*백\s*)?(?P<eok>\d[\d,]*(?:\.\d+)?)?\s*억)?"
                     r"(?:\s*(?P<man>\d[\d,]*)\s*만)?\s*(?P<unit>원|달러|위안|엔|유로)?")
_METRIC = re.compile(r"(매출)|(영업)\s*(손실|손(?!익)|적자)?|순\s*이?익|(순\s*손실)")
AMOUNT_TOLERANCE = 0.005
LAST_DIGIT_FROM = 40         # 53억 and 54억 may be one figure cut and rounded; 4조 and 5조 are not


def _amounts(text: str) -> dict:
    """{what is counted: [(amount in 억, how finely it is written), ...]} of a title: 영업익 684억 and 매출 684억
    are two kinds, and so are won and dollars, a quarter's figure and the year's to date. A loss is below 0."""
    text = _norm(text).replace("−", "-")
    out: dict = {}
    for m in _AMOUNT.finditer(text):
        if not (m["jo"] or m["thousand"] or m["hundred"] or m["eok"]):
            continue
        value, step = 0.0, 0.0
        for part, by in (("jo", 10000), ("thousand", 1000), ("hundred", 100), ("eok", 1), ("man", 0.0001)):
            if m[part]:
                number, fine = _written(m[part])
                value, step = value + number * by, fine * by
        before = text[:m.start()]
        metric = next(iter(reversed(list(_METRIC.finditer(before)))), None)
        name = "" if metric is None else "매출" if metric[1] else "영업" if metric[2] else "순익"
        if name and (m["minus"] or metric[3] or metric[4]):
            value = -value
        out.setdefault((name, "누적" in before, "별도" in before, m["unit"] or "원"), []).append((value, step))
    return out


def _same_amount(a: tuple, b: tuple) -> bool:
    """Whether two amounts may be one figure, one of them rounded or cut: 4.27조 and 4조, 905.01억 and 905억."""
    (x, x_step), (y, y_step) = a, b
    if (x < 0) != (y < 0):
        return False
    x, y, step = abs(x), abs(y), max(x_step, y_step)
    if abs(x - y) <= AMOUNT_TOLERANCE * max(x, y) or max(x, y) >= LAST_DIGIT_FROM * step >= LAST_DIGIT_FROM * abs(x - y) * 0.999:
        return True
    return any(
        int(x / step + up + 1e-6) == int(y / step + up + 1e-6) for up in (0, 0.5))


def _amounts_agree(a: dict, b: dict) -> bool:
    """False when two titles name different amounts of the same kind."""
    return all(any(_same_amount(x, y) for x in a[k] for y in b[k]) for k in a.keys() & b.keys())


def group_titles(titles, company: Company) -> list:
    """`titles` (of one week) as groups of similar ones. Order-independent: read by time, then id.
    A disclosure is a group of its own; only the same wording on the same day joins it. Titles alike but
    for a sign or a decimal point tell different figures, and so do those naming different amounts (공급계약
    100억원 and 900억원): never one group."""
    names = (company.name, *ALIASES.get(company.code, ()))
    groups, shapes, disclosures = [], [], {}
    for t in sorted(titles, key=lambda t: (t.at, t.id)):
        words = _wording(t.title)
        if is_disclosure(t):
            key = (t.at.date(), words)
            if key in disclosures:
                disclosures[key].titles.append(t)
            else:
                disclosures[key] = Group([t], True)
                groups.append(disclosures[key])
            continue
        state, grams = shape(t.title, names)
        letters, amounts = squeeze(t.title), _amounts(t.title)
        best, best_score = None, 0.0
        for group, group_state, members, wordings, figures in shapes:
            if group_state != state or wordings.get(letters, words) != words:
                continue
            score = sum(alike(grams, m) for m in members) / len(members)
            if score >= SIMILARITY and score > best_score and all(_amounts_agree(amounts, f) for f in figures):
                best, best_score = (group, members, wordings, figures), score
        if best is None:
            group = Group([t], False)
            groups.append(group)
            shapes.append((group, state, [grams], {letters: words}, [amounts] if amounts else []))
        else:
            best[0].titles.append(t)
            best[1].append(grams)
            best[2][letters] = words            # the only one of these letters: another is refused above
            if amounts:
                best[3].append(amounts)
    return groups


# ---- stories: groups the local LLM says tell one event (llm/tasks/news_story.py, plan 10.11) -------

# Words that tell another stage of a story, or trouble around it: on one side only, never one story.
_STAGE = re.compile(r"해지|취소|철회|정정|무산|해제|재개|부인")
_CONFLICT = re.compile(_TROUBLE.pattern + r"|소송|제재|과징금|압수|수사|기소|가처분")
_PERIOD = re.compile(r"(\d)\s*(?:분기|q(?![a-z]))|(상반기|하반기)|(\d+)\s*차(?![가-힣])")
def may_join(a: str, b: str) -> bool:
    """Whether titles `a` and `b` may be one story, whatever the model says: not when only one tells of
    trouble or of another stage, nor when they name different periods or amounts of the same kind."""
    a, b = _norm(a), _norm(b)
    if bool(_CONFLICT.search(a)) != bool(_CONFLICT.search(b)) or set(_STAGE.findall(a)) != set(_STAGE.findall(b)):
        return False
    pa, pb = set(_PERIOD.findall(a)), set(_PERIOD.findall(b))
    for i in range(3):
        xs, ys = {p[i] for p in pa if p[i]}, {p[i] for p in pb if p[i]}
        if xs and ys and not xs & ys:
            return False
    return _amounts_agree(_amounts(a), _amounts(b))


def join_stories(groups: list, stories: dict) -> list:
    """`groups` (of one week) with those of one story made one. `stories`: {title id: (the wording the model
    read, story)}; a group is known by its first title with one. What may_join refuses of their first titles
    stays apart, and so do groups with different amounts in any title; a disclosure always does."""
    out, parts = [], {}
    for g in sorted(groups, key=lambda g: (g.first, g.titles[0].id)):
        story = None if g.disclosure else next(
            (s for t in g.titles for wording, s in [stories.get(t.id, (None, None))] if wording == t.title), None)
        if story is None:
            out.append(g)
            continue
        same = parts.setdefault(story, [])
        head, figures = g.titles[0].title, [f for f in (_amounts(t.title) for t in g.titles) if f]
        part = next((p for p in same if all(may_join(head, other) for other in p[1])
                     and all(_amounts_agree(x, y) for x in figures for y in p[2])), None)
        if part is None:
            same.append((Group(list(g.titles), False), [head], figures))
            out.append(same[-1][0])
        else:
            part[0].titles = sorted(part[0].titles + g.titles, key=lambda t: (t.at, t.id))
            part[1].append(head)
            part[2].extend(figures)
    return out


def week_of(at: datetime) -> date:
    """The Monday of `at`'s week in Korea."""
    day = at.astimezone(KST).date()
    return day - timedelta(days=day.weekday())


def story_weeks(titles, company: Company) -> dict:
    """{Monday: article groups, oldest first} the local LLM is asked about: what the rules neither drop nor
    fold, in the weeks with two or more such groups."""
    weeks: dict = {}
    for t in titles:
        if not is_disclosure(t) and not drop_reason(t, company):
            weeks.setdefault(week_of(t.at), []).append(t)
    out = {}
    for week, members in weeks.items():
        groups = [g for g in group_titles(members, company) if not fold_group(g, company)]
        if len(groups) > 1:
            out[week] = sorted(groups, key=lambda g: (g.first, g.titles[0].id))
    return out


def _rank(group: Group) -> tuple:
    return (-len(group.outlets), -len(group.titles), -group.latest.timestamp(), group.titles[0].id)


def select(titles, company: Company, per_week: int = WEEK_GROUPS, labels: dict | None = None,
           stories: dict | None = None) -> Selection:
    """The candidates among `titles`: per Monday-Sunday week the `per_week` most widely reported article
    groups (outlets, then titles, then the latest, then id) and every disclosure kept by the rules. Folded
    groups take no place among them, and a week with room left is not filled up with them. `labels`: see fold_group;
    `stories`: see join_stories."""
    out = Selection(total=len(titles))
    weeks: dict = {}
    for t in titles:
        reason = drop_reason(t, company)
        if reason:
            out.dropped[t.id] = reason
        else:
            weeks.setdefault(week_of(t.at), []).append(t)
    for week in sorted(weeks):
        groups = group_titles(weeks[week], company)
        if stories:
            groups = join_stories(groups, stories)
        for g in groups:
            g.folded = fold_group(g, company, labels)
        out.folded += [g for g in groups if g.folded]
        articles = sorted((g for g in groups if not g.disclosure and not g.folded), key=_rank)
        out.groups += [g for g in groups if g.disclosure] + articles[:per_week]
        out.cut += articles[per_week:]
    out.groups.sort(key=lambda g: (g.first, g.titles[0].id))
    return out
