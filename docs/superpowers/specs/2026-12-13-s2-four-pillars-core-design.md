# SAZU S2 사주 원국 계산 핵심 설계

작성일: 2026-12-13  
분류: S2 사주 계산 핵심(연구·검증 단계) 설계  
문서 상태: **상세 설계서 — `feat/s2-four-pillars-core-20261023` 구현 기준, 운영 배포 미승인(`production_authorized=False`)**  
상위 결정: [ADR-0001](../../decisions/0001-no-commercial-fortune-api.md) · [ADR-0002](../../decisions/0002-express-python-boundary.md) · [품질 로드맵](../../QUALITY_ROADMAP.md)

## 1. 목적과 S2 범위

[품질 로드맵](../../QUALITY_ROADMAP.md)의 **S2 사주 계산 핵심** 단계를 구현한다. S1이 확정한 달력 변환(`calendar.py`), 시간대 정규화(`temporal.py`, `tzif.py`), 검토된 절기 시계(`term_clock.py`) 명세를 소비해 **연·월·일·시주(사주 원국), 육십갑자, 오행 단순 분포, 명명된 규칙 프로필, 불확실 구간 전수 분할과 전환 추적(trace), 규칙/버전 비교**를 결정론적으로 산출한다.

S2는 순수 계산·검증 계층이며 다음 항목을 범위에 포함하지 않는다.
- 상용 사주·만세력·운세 API 호출 및 장애 대체
- Issue `#5`로 차단된 1920–2050 KASI/JPL 절기 수치 대조 해소 선언 및 운영 승인(`production_authorized` 승격)
- S3(PostgreSQL 영속 저장, `apps/api`·`http_service.py` 공개 HTTP 엔드포인트 추가), S4(근거형 해석), S5(모바일 UI), S6(대운·세운·지장간·강약·용신·격국·궁합)

## 2. 초안(`fc4df82`)에서 확인된 결함과 보완 과제

`feat/s2-four-pillars-core-20261023`의 기존 초안(`src/sazu/pillars.py`)을 검토한 결과 다음 결함과 미구현 범위가 확인되었다.

1. **연말·연초 시간대 불변성 버그**: `_review_jie`가 `wall.year`로 `입춘`(`term_id == 1`)을 찾도록 구현되어, `2025-01-01T01:00:00Z`처럼 한국(`Asia/Seoul`, 2025년)과 미국 동부(`America/New_York`, 2024년)의 현지 연도가 다를 때 최소 절기 배치(`2024 입춘..대설 + 2025 소한`)만으로 `America/New_York` 또는 `Asia/Seoul` 한쪽이 `SOURCE_NOT_AVAILABLE`로 실패할 수 있다.
   - **해결**: `instant_utc`가 속한 절기 구간 `current = edges[rank - 1]`의 `event_year`를 기준으로 해당 연도의 `입춘`을 찾고, `소한`(`term_id == 23`, `current.event_year`의 1월)일 때는 `solar_year = current.event_year - 1`, 그 외(`term_id` 1..21)는 `solar_year = current.event_year`로 산정한다. 이로써 동일 `instant_utc`는 어떤 시간대에서 호출하더라도 동일한 연주·월주·`lichun_boundary_utc`를 반환한다.
2. **2050-12-31 23시대 `zi23`/`yazi` 경계 범위 초과**: `day_pillar()` 상한이 `2050`년으로 제한되어 있어 `2050-12-31 23:30`에서 일주가 `2051-01-01`로 넘어갈 때 `UNSUPPORTED_RANGE`가 발생한다.
   - **해결**: `day_pillar()` 허용 범위를 `date(1900, 1, 1) <= d <= date(2051, 1, 1)`로 확장한다(입력 `TimeInput.local_date`는 기존 S1 범위 `1920-01-01..2050-12-31` 유지).
3. **불변 명세 위반(`dict` 노출) 및 린트 오류**: `FourPillars.visible_elements`가 가변 `dict[str, int]`이고 `datetime.UTC` 미사용 import가 남아 있다.
   - **해결**: 동결 데이터클래스 `VisibleElements(목, 화, 토, 금, 수)`를 도입해 합계 8 불변식을 보장하고 `canonical_json` 직렬화 시 정렬된 한글 오행 키를 유지한다.
4. **전통 야자시(`s2-civil-yazi-v1`), 불확실 구간 분할, 음력 윤달 미상 연결, 규칙/판본 비교, CLI 미구현**:
   - **해결**: 아래 3~6절의 명세로 구현하고 `tests/test_pillars.py`로 검증한다.

## 3. 시간 기준과 명명된 규칙 프로필

S2의 모든 규칙 프로필은 `clock_basis = 'local_civil_wall_clock'`을 명시한다. 즉, 출생지 IANA 시간대의 **현지 법정 벽시계(`wall`)**를 기준으로 일·시 경계를 판정하며, 근거 자료 없이 경도 보정·진태양시 30분 일괄 차감·자정/정오 기본값 대입을 수행하지 않는다. 진태양시 보정 정책은 별도 천문·위치 근거가 확정된 후 신규 규칙 식별자로만 추가한다.

| 규칙 ID | 23:00–23:59 일주 | 23:00–23:59 시주 천간 기준 일간 | 00:00 일주 전환 |
|---|---|---|---|
| `s2-civil-midnight-v1` | 당일(`wall.date()`) | 당일 일간 (자시 조자시와 구분 없이 당일) | `00:00` |
| `s2-civil-zi23-v1` | 익일(`wall.date() + 1d`) | 익일 일간 | `23:00` |
| `s2-civil-yazi-v1` | 당일(`wall.date()`) | 익일 일간 (야자시/조자시 분리) | `00:00` (단, `23:00`에 시주 천간만 익일 기준 전환) |

### 육십갑자 및 원국 산출 규칙

- **일주 앵커**: `2000-01-01 = 무오(54)`(독립 교차 기준: `1984-02-02 = 병인(2)`), 그레고리력 연속 일수 기반 결정론 산출.
- **연주**: `solar_year = current.event_year - 1` (`current.term_id == 23`인 소한 구간) / `current.event_year` (입춘~대설 구간). `year_index = (solar_year - 1984) % 60` (`1984 = 갑자`).
- **월주(오호둔법)**: `month_offset = (current.term_id - 1) // 2` (`0=입춘/인월 .. 11=소한/축월`), `month_stem = (2 + 2 * (year.stem_index % 5) + month_offset) % 10`, `month_branch = (2 + month_offset) % 12`.
- **시주(오서둔법)**: `hour_branch = ((wall.hour + 1) // 2) % 12` (`23,00→자(0)`, `01,02→축(1)`, ..., `21,22→해(11)`), `hour_stem = (2 * (hour_stem_basis.stem_index % 5) + hour_branch) % 10`.
- **오행 단순 분포(`VisibleElements`)**: 연·월·일·시 4주의 천간 4개(`stem_element`) + 지지 본기 4개(`branch_primary_element`) 총 8글자의 목·화·토·금·수 개수 합(지장간/합충 가중치 미포함).

## 4. 불확실 구간 전수 분할과 전환 추적(trace)

`calculate_birth_candidates(request: TimeInput, jie_edges, ruleset_id) -> UncertainChartResult`는 표본 추출(예: 매시 정각 샘플링)을 금지하고, `normalize_time(request)`가 반환한 모든 `UtcInterval`을 **가능한 모든 사주 경계 시각의 합집합**으로 분할한다.

### 4.1 경계 수집 대상 (`(interval.start, interval.end)` 내부)

1. **절기(`jie_boundary`)**: `jie_edges` 중 구간 내부에 놓인 `edge.instant_utc`
2. **시간대 오프셋 전환(`timezone_transition`)**: `pinned.boundaries(interval.start, interval.end)` (TZif 전이 및 POSIX 미래 규칙)
3. **현지 일·시주 경계(`day_boundary`, `civil_hour_boundary`)**: `[start_wall.date() - 1d, end_wall.date() + 1d]` 범위의 각 현지 날짜와 경계 시각 `h ∈ (0, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 23)`에 대해 `temporal._points(wall_boundary, pinned.zone)`로 역산한 실제 존재하는 UTC 시각

### 4.2 분할·우연속성·병합 규칙

- 정렬·중복 제거된 분할점 `p_1 < ... < p_k`로 구간 `[start, end]`를 소구간으로 나눈다.
- 사주 경계(절기 `instant_utc >= boundary`, 일·시주 `wall.hour == h`, fold 전환)는 모두 **경계 시작 시각에서 새 값이 유효해지는 우연속(right-continuous)** 구조이므로, 소구간 `(a, b)`에서 `a_inc=True`이면 `sample = a`를, `a_inc=False`이면 `b - a >= 2µs`일 때 중간점을 취해 단일 대표 시점의 원국을 계산한다(1µs 미만의 비정수 간격은 구조상 발생하지 않는다).
- `interval.end_inclusive=True`인 경우 `interval.end` 점 자체도 별도 평가하며, 직전 소구간과 4주가 같으면 `end_inclusive=True`로 합치고, 다르면 단일 점 윈도우 `[end, end]`를 추가한다.
- 동일 `UtcInterval` 내부에서 인접한 소구간이 같은 4주 `(year, month, day, hour)`를 가지면 하나의 `ChartWindow`로 병합한다.
- 각 분할점에서 직전/직후 소구간의 4주를 비교해 바뀐 주(`'year'`, `'month'`, `'day'`, `'hour'`)를 계산한다. 실제로 주가 바뀌었거나 `jie_boundary`·`timezone_transition`에 해당하는 경계는 `TransitionTrace`로 보존한다.
- 서로 분리된 창(예: `midnight` 미상 시간대의 `00:00..01:00`과 `23:00..24:00`)이 동일한 `(year, month, day, hour)`를 산출하면 하나의 `CandidateChartGroup`으로 묶고 `windows` 튜플에 시간 창을 모두 나열한다.
- `PillarCertainty(year_fixed, month_fixed, day_fixed, hour_fixed)`는 전체 `candidates`에서 각 주가 유일한지 여부로 계산한다.

## 5. 음력 윤달 연결 · 비교 · 오프라인 CLI 명세

- **음력 연결(`calculate_calendar_birth_candidates`)**: `convert_calendar(calendar_request)`의 모든 유효 `CalendarDate` 후보(예: `leap='unknown'`에서 평달·윤달 2건)에 대해 `calculate_birth_candidates`를 수행하고 원본 `CalendarResult` 출처 메타데이터를 유지한다. 단, 복수 양력 날짜가 산출된 상태에서 단일 절대 `end_local`을 요구하는 `precision='interval'`은 모호한 조합이므로 `INVALID_INPUT`으로 거절한다.
- **규칙 비교(`compare_rulesets`)**: 동일 `(instant_utc, zone, jie_edges)`에서 요청된 규칙 프로필들(`s2-civil-midnight-v1`, `s2-civil-zi23-v1`, `s2-civil-yazi-v1`)의 결과를 비교해 `identical_across_rulesets`와 `differing_pillars`를 반환한다.
- **차트 비교(`diff_charts`)**: 두 `FourPillars` 사이의 변경된 주, `visible_elements` 변화 여부, 규칙 변경 여부, 원천·모델·시계 출처(`source_sha256`, `ephemeris_model_id`, `clock_model_id`) 변경 여부를 구조화된 `ChartDiff`로 반환한다.
- **오프라인 CLI (`src/sazu/cli.py`)**:
  - `python -m sazu pillars`: `time_input` 또는 `calendar_input` + `jie_edges` + `ruleset_id`를 받아 `UncertainChartResult` 또는 `CalendarChartCandidates`를 반환한다.
  - `python -m sazu compare-rulesets`: `instant_utc`, `zone`, `jie_edges`, 선택적 `rulesets`를 받아 `RulesetComparison`을 반환한다.
  - `apps/api/`와 `src/sazu/http_service.py`에는 S2 엔드포인트를 추가하지 않으며(`tests/test_http_service.py`의 `/internal/v1/pillars` 404 격리 유지), 모든 응답의 `production_authorized`는 항상 `False`다.

## 6. 검증 기준

1. 독립 일주 앵커(1970·1984·2000·2024 및 윤달)와 5호둔·5서둔 전 계통 교차 검증
2. 연말·연초 시간대 불변성(`Asia/Seoul`·`America/New_York`·`Pacific/Kiritimati`) 및 `2050-12-31 23시대` 3규칙 경계 검증
3. `instant` fold(서울 1988-10-09 한로 걸침 포함)·gap, `minute_bucket`, `rounded_minute`, `interval`(`end_inclusive`), `unknown`(평일·입춘일·1988-05-08 DST 점프·1954-03-21 오프셋 점프) 전수 검증
4. `VisibleElements` 불변성 및 `canonical_json` 결정론 직렬화
5. `korean_lunar` `leap='unknown'` 분기 및 `compare_rulesets`/`diff_charts` 검증
6. `python -m sazu pillars` / `compare-rulesets` CLI 서브프로세스 정상·오류 격리 검증
7. 기존 S1/HTTP/패키징/달력 전수 테스트 및 Express 게이트웨이 테스트 무결성 유지 (`SAZU_KERNEL` 조건부 통합 시험 포함)
