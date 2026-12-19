# DART 자료 정제 · 로컬 LLM 연동 계획 (2026-12-19)

범위: 맥미니 로컬 LLM(`qwen4:35b-a3b`, Ollama)을 Nexus 서버에 붙이고, **기업 정보 화면에 나타나지 않는 DART 자료**를 원인별로 진단한 뒤 LLM으로 고칠 수 있는 부분을 시험한다. 근거: `docs/dart_db_plan_2026-11-26.md`, `src/services/company_info.py`, `src/services/dart_financials.py`, `src/data/dart/segments/`.

## 1. 원칙

1. **숫자는 코드가 읽는다.** LLM은 표의 위치·행 역할·단위·기간·분류·이름 대응만 답한다. 금액은 기존 파서가 그 위치에서 읽고, 기존 검산(부문 합 + 조정 ≈ 매출, 1% 이내)을 통과해야 저장한다.
2. **프론티어 토큰을 쓰지 않는다.** 정제는 규칙(코드) → 로컬 LLM 순서이고, 로컬이 실패한 건은 검토 대기로 남긴다. Claude·Codex 한도는 구현·검증·투자위원회 심사에 쓴다.
3. **`fin_std`(매출·손익)에는 LLM이 관여하지 않는다.** 대상은 사업부별 매출(`segment_rev`)과 그 보조 정보뿐이다.
4. **재현 가능해야 한다.** 모든 호출은 모델·프롬프트 판·입력 해시·출력을 기록하고, 같은 입력은 다시 부르지 않는다.

## 2. 기업 정보 화면에 자료가 안 나오는 원인

| 구분 | 화면 표시 | 원인 | LLM 대상 |
|---|---|---|---|
| E1 | "DART 재무 데이터가 아직 없습니다" | 수집 대상 아님(ETF·스팩·우선주·신규 상장), 종목코드 → 고유번호 대응 없음, 아직 수집 전 | 아니오 — 규칙·수집 범위 문제 |
| E2 | "결산 주기가 12개월이 아닌 회사…" | 6·3개월 결산(리츠 등) | 아니오 — 지원 범위 결정 |
| E3 | 매출·손익 표의 빈 칸 | 013(자료 없음) 기간, 정정 이전 기준일, 연결↔별도 전환 | 아니오 — 결측 사유 표시(규칙) |
| S1 | 사업부 "확인 필요"(`review`) | 부문표를 찾지 못함 | **예 — 표 위치 찾기** |
| S2 | 사업부 "합계 불일치"(`sum_mismatch`) | 잘못된 표·행을 읽었거나 조정행 누락 | **예 — 표·행 역할 다시 찾기** |
| S3 | 사업부 "읽기 실패"(`error`) | 파서 예외 | 아니오 — 코드 수정 |
| S4 | 사업부 "기간 미확정"(`basis_unknown`) | 표가 3개월인지 누적인지 밝히지 않음 | **예 — 머리글·본문 문구로 기간 판단** |
| S5 | 분류 "분류 미확인"(`axis=unknown`) | 부문·제품·지역·매출유형 판정 실패 | **예 — 표 분류** |
| S6 | 연도 사이 증감이 끊김 | 사업부 개편·명칭 변경(`segment_map` 없음), 총액↔순액 전환, 분류 기준 변경 | **예(매핑 제안)** / 총액·순액은 규칙 |
| S7 | 사업부 자료 없음(재무는 있음) | 대상 종목 밖(Universe KOSPI·KOSDAQ + `segment_targets.json`만 수집) | 아니오 — 대상 확대 결정 |

**먼저 할 일은 측정이다.** 맥미니 `dart.db`에서 위 구분별 건수(종목 수·기간 수)를 세어, LLM이 고칠 수 있는 몫(S1·S2·S4·S5·S6)이 얼마인지 확인한다.

## 3. 모델 · 실행 환경

| 항목 | 값 |
|---|---|
| 실행기 | Ollama, `127.0.0.1:11434`(외부 공개 없음) |
| 모델 | `qwen4:35b-a3b`(36 GB). `qwen3.8:27b-mlx`는 비교 시험에서만 사용 |
| API | Ollama 기본 API `/api/chat`. 요청마다 `options.num_ctx`를 지정하고(기본값은 짧아 입력이 잘림), `format`에 JSON 스키마를 넣는다. `temperature` 0 |
| 컨텍스트 | 기본 16,384. 원문 슬라이스는 평균 17 KB · 최대 33 KB. 입력 토큰이 한도의 90%를 넘으면 오류로 처리(잘린 채로 판독 금지) |
| 메모리 | 한 번에 모델 하나(`OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=1`). 64 GB에서 서버 · Paperclip · 에이전트 CLI와 같이 돈다 |
| 시작 | 로그인 없이 부팅 시 시작(LaunchDaemon, Desk 서버와 같은 방식). `brew services`는 로그인해야 뜨므로 쓰지 않는다 |
| 실행 시간 | 대량 작업은 밤(예: 01:00~06:00)에 worker 대기열로 한 건씩. 작업별 하루 처리량 상한 |

## 4. 코드 구성

```
src/llm/
  client.py     # Ollama /api/chat 호출: 모델·num_ctx·JSON 스키마·시간 제한·재시도, 토큰 수·소요 시간 반환
  store.py      # llm.db (llm_extract 표) — dart.db와 분리해 수집 잠금과 다투지 않음
  tasks/        # 작업별 프롬프트 · 스키마 · 판 번호 (segment_locate, segment_basis, segment_axis, segment_map_suggest)
tools/llm_check.py        # 연결 · 모델 · 응답 시간 점검
tools/dart_gaps.py        # 2장 구분별 건수 보고 (LLM 없음)
tools/llm_pilot_segments.py  # 표본으로 LLM 판독 → 기존 파서로 금액 읽기 → 검산, 결과 표 (DB에 쓰지 않음)
```

`llm_extract` 표: `id, task, task_version, model, input_hash, rcept_no, corp_code, fiscal_year, fiscal_q, request_tokens, response_tokens, seconds, output_json, outcome('ok'|'rejected'|'invalid'|'error'), created_at`. `(task, task_version, model, input_hash)`가 같으면 다시 부르지 않는다.

## 5. 작업 정의 (1차)

| 작업 | 입력 | LLM 출력(JSON) | 채택 조건 |
|---|---|---|---|
| `segment_locate` (S1·S2) | 원문 슬라이스의 후보 표 목록(번호·캡션·머리글·행 이름·앞 문단, 금액 칸 제외) + 그 기간 매출 | 표 번호, 부문 행 이름 목록, 조정 행 이름 목록, 단위, 기간(당기/전기 · 3개월/누적) | 기존 파서가 그 표·행에서 금액을 읽어 **검산 통과** |
| `segment_basis` (S4) | 해당 표의 머리글과 앞 문단 | `q` / `ytd` / `unknown` + 근거 문구(원문 인용) | 인용 문구가 원문에 실제로 있고, 그 기준으로 검산 통과 |
| `segment_axis` (S5) | 표 캡션 · 머리글 · 행 이름 | `segment`/`product`/`region`/`sales_type`/`customer`/`cost`/`other` | 규칙 판정과 같으면 확정, 다르면 검토 대기 |
| `segment_map_suggest` (S6) | 한 회사의 연도별 부문명 목록 + 개편 관련 문단 | 이전 이름 → 새 이름 대응, 근거 문구 | 겹치는 기간 금액이 이어지면(개편 전 합 ≈ 개편 후 합, 1%) 자동, 아니면 사용자 승인 |

금액 칸을 입력에서 빼는 이유: 모델이 숫자를 베끼거나 계산하지 못하게 하고, 입력 토큰도 줄인다.

## 6. 시험(파일럿)

- 정답 표본: 기존 부문 표본 58건(회귀, 결과가 바뀌면 안 됨) + 2장 측정에서 뽑은 S1·S2 30건, S4 10건, S5 10건(사람이 정답 기록).
- 측정: 검산 통과율, **잘못 채택 0건**, JSON 오류율, 건당 시간, 입력 토큰, 최대 메모리.
- 두 모델(`qwen4:35b-a3b`, `qwen3.8:27b-mlx`)을 같은 입력으로 비교하되 기본은 `qwen4:35b-a3b`.
- 통과 기준을 만족하면 worker 작업 `dart-llm`으로 켠다(밤 대기열). 채택된 행은 `segment_rev.source`에 `llm_` 접두를 붙이고 화면에 "AI 판독"으로 표시.

## 7. 하지 않는 것

- LLM이 금액을 쓰거나 고치는 것, `fin_std` 변경.
- 프론티어 모델로 정제 대기열을 처리하는 것.
- E1·E2·E3·S3·S7을 LLM으로 메우는 것(수집 범위·코드 문제).
- 전략·백테스트에 LLM 결과를 쓰는 것.

## 8. 진행 상황

### 1단계 (2026-12-19 구현) — 연결 · 진단 · 시험 도구, DB에 쓰지 않음

| 항목 | 상태 | 위치 |
|---|---|---|
| Ollama LaunchDaemon (`127.0.0.1:11434`, 모델 1개 · 요청 1개 · 10분 유지, 로그 `~/source-code/nexus/logs/llm.log`) | 구현 (맥미니에서 설치 확인 필요) | `deploy/macos/com.nexus-trading.llm.plist.template`, `install.sh llm-install / llm-uninstall / llm-status / llm-render`, `deploy/macos/README.md` 9장 |
| 클라이언트: `/api/chat`, `num_ctx` · `temperature` 0 · JSON 스키마, 시간 제한 300초 · 재시도 1회(연결 실패 · 시간 초과만), 토큰 수 · 소요 시간, 입력이 `num_ctx`의 90% 초과면 오류(호출 전 추정 + 응답의 `prompt_eval_count`), 루프백 주소만 허용 | 구현 | `src/llm/client.py` (`NEXUS_LLM_URL` / `_MODEL` / `_CTX` / `_TIMEOUT_S`) |
| `llm.db` `llm_extract` (4장의 열 그대로), 같은 (작업, 판, 모델, 입력 해시)는 저장된 답을 돌려줌. `error`(연결 · 컨텍스트)는 다시 부름, `invalid`(형식 오류)는 원문을 남기고 재사용 | 구현 | `src/llm/store.py`, `paths.LLM_DB_FILE` |
| `segment_locate` 판 1: 부문 주석 영역의 표(최대 30개; 번호 · 캡션 · 앞 문단 · 열 이름 · 행 이름 · 단위 표기, 금액 칸 제외) → 5장 출력 + `segments_are`(행/열) · `amount_line`. 답한 위치에서 기존 파서(`table_candidates`)가 금액을 읽고 `Candidate.check`(1%) 통과만 통과 | 구현 | `src/llm/tasks/segment_locate.py` |
| 2장 원인별 건수(E1~E3, S1~S7; 종목 수 · 기간 수 · 사유 · 예시 5개), LLM 없음 | 구현 | `src/data/dart/gaps.py`, `tools/dart_gaps.py` → `report/dart_gaps_<날짜>.md` |
| 파일럿: S1 · S2 최대 N건(기본 30), `--model` 비교, `--regression`; 건별 통과/거부/형식 오류/오류, 시간, 입력 토큰 | 구현 | `src/llm/pilot.py`, `tools/llm_pilot_segments.py` → `report/llm_pilot_<날짜>.md` |
| `llm_check`: 연결 · 버전 · 모델 존재 · 짧은 JSON 응답 · 시간 · `ollama ps` | 구현 | `tools/llm_check.py` |

1단계에서 계획과 다르게 정한 것:

- **회귀 표본 58건**: 예전 표본 목록은 저장된 적이 없다(커밋 `4b2ca74` 설명에만 건수가 있음). `--regression`은 대상 종목의
  규칙 판독 `seg_fetch.status='ok'` · `source='html_segment'` 기간을 접수 순으로 고르게 58건 뽑고, `--receipts FILE`(접수번호 한 줄에 하나)로
  정확한 목록을 줄 수 있다. 결과는 저장된 `segment_rev`와 부문 · 금액이 같은지(`same` / `changed` / `lost`)로 본다.
- 파일럿은 저장된 원문 슬라이스(`cache/dart/seg_doc`)가 있는 건만 돈다. DART에 원문을 다시 묻지 않는다(없으면 "건너뜀").
- E3은 "기간 창(`SEGMENT_QUARTER_YEARS`) 안에 공시된 기간 중 매출 · 영업이익 칸이 빈 것"으로 센다. S7은 대상 밖 회사 수(재무만 수집)와
  대상인데 아직 사업부 판독이 없는 종목을 따로 적는다. 금융업 등 매출 검산 불가(`na`) 기간은 세지 않고 건수만 적는다.

### 첫 측정 (맥미니 dart.db, 2026-12-19)과 정정

첫 보고서는 공백을 크게 셌다. `gaps.py`를 고친 뒤(같은 날) 대상 1201종목의 결과:

| 구분 | 첫 보고서 | 정정 후 | 정정 내용 |
|---|---:|---:|---|
| E1 | 203종목 | 5종목 | ETF · ETN 186, 우선주 12는 회사 주식이 아니므로 따로 적음(KRX 주식 목록에 없으면 ETF · ETN, 이름으로 우선주 · 스팩) |
| E3 | 818기간 | 421기간 | 금융업 매출 빈 칸(revenue_na, 설계상 해당 없음) 397기간을 따로 적음. 사유는 빈 칸(매출 · 영업이익)과 원인이 되는 이슈만(정보성 `from_document` 등 제외) |
| S1 | 1133기간 | 1133 (LLM 대상 384) | 749기간은 제품별 매출이 이미 화면에 나옴. 부문 · 제품 모두 없는 384기간만 LLM 대상 |
| S6 | 947기간 | 947 (LLM 대상 398) | 이름 변경 후보 211 · 판독 출처 차이 187만 대상. 축 변경 188, 단일 ↔ 복수 119, 추가만 130, 삭제 · 매각만 112는 실제 개편 |
| S7 | 1647 | 0 | 대상 밖 회사(재무만 수집) 1647곳은 표 밖에 따로 적음 |

LLM이 고칠 수 있는 몫은 2479기간이 아니라 **약 1180기간**(S2 394 + S1 384 + S6 398 + S4 5)이다.

**2단계 우선순위(정정 반영)**: ① `segment_locate`를 S2(394, 표는 읽었고 합계만 안 맞음) → S1 빈 기간(384) 순서로.
파일럿 표본도 이 순서(`pilot.problem_cases`: S2 먼저, 종목마다 최신 기간부터 돌아가며). ② `segment_map_suggest`(S6 이름 변경 211 ·
판독 출처 차이 187). ③ `segment_basis`(S4 5기간) · `segment_axis`(S5 0기간)는 규모가 없어 **보류**.

### 남은 것

- 맥미니에서 설치 · `llm_check` · `dart_gaps` · 파일럿 실행, 결과로 통과 기준(잘못 채택 0건, 형식 오류율, 건당 시간) 판단.
- S1 · S2 정답 기록(사람), S4 10건 · S5 10건 표본.
- `segment_map_suggest` 작업(`segment_basis` · `segment_axis`는 보류, 위 우선순위).
- 채택 결과를 `segment_rev`에 쓰기(`source` `llm_` 접두, 화면 "AI 판독"), worker 밤 대기열(`dart-llm`) · 하루 처리량 상한.
