# 대시보드 탭 구현 계획 (2026-12-04)

근거: `code review/codex.md`(Trading Universe · Total Asset 통합 대시보드 검토)와 현재 코드(PR #130 이후 작업 트리)를 대조해 만든 실행 계획이다.
codex.md의 권장안 — **기존 탭을 그대로 두고 읽기 전용 `대시보드` 탭을 하나 추가**, 값은 원본 탭이 이미 만든 결과를 받아 쓰고 새 조회 · 타이머 · DB 읽기를 만들지 않음 — 을 따른다.

## 1. 화면

```
┌ 시장 ───────────────────────────────────────────────────────────────┐
│ KOSPI 2,612.3 +0.8% │ KOSDAQ 712.4 −0.3% │ S&P500 6,021 +0.4% │ Nasdaq 19,812 +0.6% │  수신 15:31
├ 내 자산 (원) ─────────────────────────┬ 올해 성과 ─────────────────────┤
│ 총자산 · 총 손익 · 이번 주 손익          │ TWR (올해) · KOSPI (같은 기간) · MWR (올해) │ 기준일 12-04
├ 운용자산 구성 ────────────────────────┬ 투자 시작 이후 TWR vs KOSPI ───────┤
│  (도넛: 주식 · 예수금 · CMA, 중앙 합계)   │  (주간 선 그래프 2개, 같은 % 축)      │
└──────────────────────────────────────┴───────────────────────────────┘
```

- 시장 카드는 클릭하면 Trading Universe로, 자산 · 성과 칸은 Total Asset으로 이동한다(편집은 원래 탭에서).
- 숫자 칸은 `KpiStrip`(값 폭 예약 8.75, 색 · `-` 규칙 8.73)을 그대로 쓴다. 좁은 창에서는 시장 카드 4칸을 2×2로 접는다.
- 지표 이름에 단위와 기간을 붙인다: "총자산 (원)", "TWR (올해)", "투자 시작 이후".

## 2. 데이터 — 무엇을 어디서 받나

| 영역 | 원본 | 받는 값 | 비고 |
|---|---|---|---|
| 시장 | `UniverseTab.all_data`의 지수 행(`is_index`) | `ticker`, `price`, `changes["1d"]` | 식별은 **ticker**(`^KS11` · `^KQ11` · `^GSPC` · `^IXIC`)로. 행 번호 · 표시명(`name`, 번역 · 정렬 영향)에 기대지 않는다. Nasdaq은 종합지수(`^IXIC`), Nasdaq 100(`^NDX`)이 아님. 지수 행은 시작 시 `universe_cache.json`에서도 채워지므로 앱을 열자마자 이전 값이 보인다. |
| 내 자산 | Total Asset의 `build()` 결과 `summary` | `total`, `total_pl`, `date`, `since` | 이번 주 손익은 지금 `_fill_week_pl()`(탭 안)에만 있으므로 `assets_calc.week_pl(weekly, total_pl, today)`로 분리해 두 화면이 같이 쓴다. |
| 올해 성과 | 같은 `summary` | `twr_ytd`, `kospi_ytd`, `mwr_ytd` | 세 값 모두 이미 계산됨. 올해 시작한 계좌면 `since`를 날짜로 표시. MWR 해가 없으면 `None` → `-`. |
| 구성 도넛 | 결과 `daily[-1]` | `stocks`, `cash`, `cma` | 중앙 = 셋의 합(`securities`). `stock_account`는 예수금이 들어 있으므로 주식 조각은 `stocks`. |
| 성과 선 | 결과 `weekly` | `date`, `twr`, `kospi_cum` | `kospi_cum`이 `None`인 주는 선을 끊는다(NaN). |

codex.md와 다른 점 · 보충:
- 시장 값에는 원천 시각이 없다(지수 행에 날짜 필드 없음). 카드에는 **마지막 수신 시각**을 쓰고 그렇게 이름 붙인다. 한국 장 종료 뒤 미국만 갱신되는 경우를 구분하려면 행마다 수신 시각이 필요하다 — 1차에서는 영역 단위 수신 시각만, 행 단위는 2차 과제(데이터 층 `fetch_indice_as_stock`에 `asof` 추가).
- 실제 기록에는 예수금이 음수인 날이 있었다(합성 테스트 데이터에도 −652). 도넛은 세 값이 모두 0 이상이고 합이 양수일 때만 그리고, 아니면 부호 있는 금액표로 바꾼다(codex.md와 같음).

## 3. 갱신 연결

1. **Universe → 대시보드**: `UniverseTab`에 `index_rows_changed = pyqtSignal(list)`를 추가하고, `all_data`가 바뀌는 세 지점(캐시 로드 · 전체 갱신 완료 · 경량 갱신 `_on_universe_lightweight_loaded`)에서 지수 행의 사본(필요한 키만)을 보낸다. 실패는 기존 `refresh_failed(str)`를 대시보드에도 연결해 시장 영역에만 "이전 값 · 마지막 성공 시각"을 표시.
2. **Total Asset → 대시보드**: `TradingRecordTab`에 `result_ready = pyqtSignal(dict)` · `result_failed = pyqtSignal(str)`를 추가. `show_result()`에서(자동 갱신이 아무것도 바꾸지 않아 다시 그리지 않는 경우에도 성공 시각은 갱신되도록 `_same_result` 판정 **전에**) 보낸다. 마감 주 스냅샷 저장은 지금처럼 Total Asset에서만 한 번.
3. **최초 로딩 공유**: 지금 Total Asset은 처음 보일 때(`showEvent`) 한 번 계산하고, 그 뒤에야 60초 자동 갱신 대상이 된다. 대시보드를 먼저 열면 자산이 비어 있게 되므로 `TradingRecordTab.ensure_loaded()`(= `_loaded_once` 설정 + `refresh()`)를 만들어 `showEvent`와 대시보드의 `showEvent`가 같이 부른다. `refresh()`는 이미 실행 중인 스레드가 있으면 돌아가므로 두 화면을 연달아 열어도 작업자는 하나.
4. **타이머 · 조회 추가 없음**: 대시보드는 스레드를 갖지 않는다(그래도 `ThreadOwnerMixin`을 섞어 `collect_threads_to_stop()`이 빈 목록을 돌려주게). `MainWindow`가 신호만 연결한다. 탭끼리는 서로 참조하지 않는다(CLAUDE.md 규칙).
5. **언어 전환**: `export_state()`/`import_state()`로 마지막 시장 행 · 자산 결과를 넘겨, 재구성 직후에도 값이 보이게 한다.

## 4. 단계

| 단계 | 내용 | 파일 | 테스트 |
|---|---|---|---|
| 1. 준비 리팩터 | `assets_calc.week_pl()` 분리(Total Asset은 이를 호출), `ensure_loaded()`, `result_ready`/`result_failed`, `index_rows_changed` | `ui/assets_calc.py`, `ui/assets_tab.py`, `ui/universe_tab.py` | 기존 테스트 그대로 통과 + week_pl 단위 테스트, 신호 발행 테스트 |
| 2. 순수 계산 | `ui/dashboard_calc.py`(Qt 없음): `market_cards(rows)` → 4개 카드(없는 지수는 결측), `asset_cards(result, today)`, `composition(daily_last)` → 조각 또는 "표로" 판정, `perf_series(weekly)` | 새 파일 | 합성 입력: 정렬 · 번역과 무관한 ticker 매칭, 0원 / 빈 장부 / MWR 없음 / 음수 예수금 구분 |
| 3. 숫자 화면 | `ui/dashboard_tab.py` `DashboardTab`: 시장 카드 · 자산 · 성과 `KpiStrip`, 영역별 상태 줄(기준일 · 수신 시각 · 이전 값), 클릭 이동 신호 `open_tab_requested(str)` | 새 파일, `main.py` | 오프스크린: 폭별 좌표(2×2 접힘), 로딩 전후 칸 위치 불변, 한쪽 실패 시 다른 영역 유지 |
| 4. 차트 | 도넛(`Axes.pie`, `wedgeprops=width`) · 성과 선. 기존 `dialogs/assets_chart.py`의 `FigureCanvasQTAgg` + `draw_idle()` 패턴, `apply_matplotlib_theme` 색. 바뀐 차트만 다시 그림(시장만 바뀌면 차트 그대로) | `ui/dashboard_charts.py` | 렌더 스모크, 다시 그리기 횟수 |
| 5. 연결 · 문서 | `MainWindow`에 탭 추가 · 신호 연결, `export/import_state`, `docs/ui.md` 8.76, `roadmap.md`, `CLAUDE.md`(탭 수 · 파일 목록) | `main.py`, 문서 | 전체 pytest + ruff, 조회 횟수(대시보드 → Total Asset 왕복 시 `AssetTrendThread` 1회) |

## 5. 검증 시나리오 (codex.md 표를 테스트로)

| 시나리오 | 통과 기준 | 테스트 방식 |
|---|---|---|
| 자동 갱신 끔, 대시보드 먼저 열고 조회 중 Total Asset으로 이동 | 자산 조회 1회, 두 화면 같은 값, 왕복해도 추가 조회 없음 | `AssetTrendThread.start` 패치 호출 수 |
| Universe 검색 · 필터 · 정렬 · 언어 변경 | 시장 카드의 지수가 바뀌지 않음 | 정렬 바꾼 `all_data`로 `market_cards` |
| 주식 계좌 ↔ CMA 이체, 출금 후 재입금 | 대시보드 = Total Asset, 이체만으로 손익 없음 | 같은 `result`로 두 화면 값 대조 |
| 전주 없음 · 0원 · MWR 해 없음 · 빈 장부 · 한쪽 실패 | `-` / `0` / 이전 값을 구분, 실패 영역만 표시 | 순수 함수 + 탭 테스트 |
| 좁은 창 · 언어 전환 · 자동 갱신 중 종료 | 금액 안 잘림, 값 복원, 종료 절차 정상 | 오프스크린 좌표, `export/import_state`, `collect_threads_to_stop` |

## 6. 결정 (2026-12-04 사용자: 맨 앞 · 차트도 이번에 · 지수는 권장안) — 구현은 docs/ui.md 8.76

이하 결정 전의 선택지

1. **탭 위치**: codex.md는 네 탭 **뒤**에 추가. "첫 화면"이 목적이면 **맨 앞**에 두고 시작 탭으로 하는 쪽이 맞다 — 권장: 맨 앞.
2. **탭 이름**: `Dashboard`(최상위 탭 이름은 영어 규칙, CLAUDE.md) — 권장.
3. **차트 범위**: 1차에 도넛 + 성과 선까지 넣을지, 숫자 화면(단계 1-3, 5)만 먼저 낼지 — 권장: 숫자 먼저, 차트는 다음 PR.
4. **시장 지수**: KOSPI · KOSDAQ · S&P500 · Nasdaq 4개 고정인지, Universe의 다른 지수 행(VIX · 환율 등)도 고를 수 있게 할지 — 권장: 4개 고정.
