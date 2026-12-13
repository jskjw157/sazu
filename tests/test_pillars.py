"""Comprehensive S2 four-pillars core tests (TDD)."""
from dataclasses import FrozenInstanceError
from datetime import UTC, date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from sazu.calendar import CalendarInput
from sazu.errors import SazuError
import sazu.pillars as pillars
from sazu.pillars import (
    RULESET_MIDNIGHT,
    RULESET_ZI23,
    CyclePillar,
    JieBoundary,
    calculate_exact_chart,
    calculate_instant_candidates,
    day_pillar,
    jie_edges_from_reviewed,
    sexagenary_pillar,
)
from sazu.serde import canonical_json, digest
from sazu.temporal import TimeInput
from sazu.term_clock import ReviewedSolarTerm, UtcProjection

ROOT = Path(__file__).resolve().parents[1]
KST = timezone(timedelta(hours=9))
SRC_HASH = '1' * 64
EPHEM_HASH = '2' * 64
CLOCK_HASH = '3' * 64
MODEL_HASH = '4' * 64

# Synthetic fixed-KST jie instants for deterministic unit testing (not official truth).
_SYNTH_JIE_DAYS = {
    1: (2, 4, 11, 14, 32),   # 입춘
    3: (3, 5, 16, 22, 0),    # 경칩
    5: (4, 4, 20, 48, 0),    # 청명
    7: (5, 5, 13, 56, 0),    # 입하
    9: (6, 5, 17, 56, 0),    # 망종
    11: (7, 6, 22, 20, 0),   # 소서
    13: (8, 7, 13, 51, 0),   # 입추
    15: (9, 7, 17, 51, 0),   # 백로
    17: (10, 8, 9, 40, 0),   # 한로
    19: (11, 7, 12, 4, 0),   # 입동
    21: (12, 7, 5, 5, 0),    # 대설
    23: (1, 5, 11, 32, 0),   # 소한
}
_TERM_NAMES = {
    1: '입춘', 3: '경칩', 5: '청명', 7: '입하', 9: '망종', 11: '소서',
    13: '입추', 15: '백로', 17: '한로', 19: '입동', 21: '대설', 23: '소한',
}


def make_jie_edges(start_year: int, end_year: int, *,
                   clock_status: str = 'modern_utc',
                   source_sha256: str = SRC_HASH,
                   ephemeris_model_id: str = EPHEM_HASH,
                   clock_model_id: str = CLOCK_HASH,
                   overrides: dict[tuple[int, int], datetime] | None = None) -> tuple[JieBoundary, ...]:
    items: list[JieBoundary] = []
    overrides = overrides or {}
    for year in range(start_year, end_year + 1):
        for term_id in range(1, 24, 2):
            if (year, term_id) in overrides:
                inst = overrides[(year, term_id)]
            else:
                m, d, hh, mm, ss = _SYNTH_JIE_DAYS[term_id]
                inst = datetime(year, m, d, hh, mm, ss, tzinfo=KST).astimezone(UTC)
            items.append(JieBoundary(
                event_year=year,
                term_id=term_id,
                instant_utc=inst,
                source_sha256=source_sha256,
                ephemeris_model_id=ephemeris_model_id,
                clock_model_id=clock_model_id,
                clock_status=clock_status,
            ))
    items.sort(key=lambda b: b.instant_utc)
    return tuple(items)


def make_reviewed_terms(year: int, *, clock_status: str = 'modern_utc',
                        comparable: bool = True,
                        production_authorized: bool = False) -> tuple[ReviewedSolarTerm, ...]:
    events: list[ReviewedSolarTerm] = []
    for kasi_id in range(1, 25):
        term_id = kasi_id if kasi_id % 2 == 1 else kasi_id - 1
        m, d, hh, mm, ss = _SYNTH_JIE_DAYS[term_id]
        base = datetime(year, m, d, hh, mm, ss, tzinfo=KST).astimezone(UTC)
        if kasi_id % 2 == 0:
            base += timedelta(days=14)
        inst = base if clock_status != 'historical_clock_unresolved' else None
        clock = UtcProjection(
            instant_utc=inst,
            status=clock_status,
            comparable_as_utc=comparable,
            clock_model_id=CLOCK_HASH,
            reviewed_through=date(2026, 12, 31),
            tt_part1=2460000.5,
            tt_part2=0.0,
            erfa_status=0,
            production_authorized=False,
        )
        events.append(ReviewedSolarTerm(
            event_year=year,
            kasi_id=kasi_id,
            name=_TERM_NAMES.get(kasi_id, f'중기{kasi_id}'),
            longitude=(315 + 15 * (kasi_id - 1)) % 360,
            tt_jd=2460000.5 + kasi_id,
            clock=clock,
            ephemeris_model_id=EPHEM_HASH,
            model_id=MODEL_HASH,
            source_id='synth-test',
            source_sha256=SRC_HASH,
            production_authorized=production_authorized,
        ))
    return tuple(events)


def invoke_cli(command: str, payload: dict | bytes) -> tuple[subprocess.CompletedProcess, dict]:
    env = os.environ.copy()
    env['PYTHONPATH'] = str(ROOT / 'src')
    raw = payload if isinstance(payload, bytes) else canonical_json(payload).encode('utf-8')
    proc = subprocess.run(
        [sys.executable, '-m', 'sazu', command],
        input=raw,
        capture_output=True,
        cwd=ROOT,
        env=env,
        timeout=15,
    )
    return proc, json.loads(proc.stdout)


# 1. Sexagenary & Day Pillar Verification
@pytest.mark.parametrize('ymd,expected_name', [
    ((1970, 1, 1), '신사'),
    ((1984, 2, 2), '병인'),
    ((2000, 1, 1), '무오'),
    ((2000, 2, 28), '병진'),
    ((2000, 2, 29), '정사'),
    ((2000, 3, 1), '무오'),
    ((2024, 1, 1), '갑자'),
    ((2024, 2, 4), '무술'),
    ((2024, 2, 28), '임술'),
    ((2024, 2, 29), '계해'),
    ((2024, 3, 1), '갑자'),
])
def test_day_pillar_independent_anchors(ymd, expected_name):
    assert day_pillar(date(*ymd)).name == expected_name


def test_day_pillar_range_and_type_guards():
    assert CyclePillar(0).name == '갑자' and CyclePillar(59).name == '계해'
    with pytest.raises(SazuError):
        CyclePillar(60)
    assert day_pillar(date(1900, 1, 1)).name == '갑술'
    assert day_pillar(date(2050, 12, 31)).name == '을유'
    # Needed when 2050-12-31 23:xx advances to next civil day under zi23/yazi
    assert day_pillar(date(2051, 1, 1)).name == '병술'
    for bad in (date(1899, 12, 31), date(2051, 1, 2)):
        with pytest.raises(SazuError) as exc:
            day_pillar(bad)
        assert exc.value.code == 'UNSUPPORTED_RANGE'
    with pytest.raises(SazuError) as exc:
        day_pillar(datetime(2024, 1, 1))  # type: ignore[arg-type]
    assert exc.value.code == 'INVALID_INPUT'
    with pytest.raises(SazuError):
        sexagenary_pillar(True)  # type: ignore[arg-type]


# 2. JieBoundary & S1 Bridge
def test_jie_edges_from_reviewed_filters_and_validates():
    terms = make_reviewed_terms(2024) + make_reviewed_terms(2025)
    edges = jie_edges_from_reviewed(terms)
    assert len(edges) == 24
    assert all(e.term_id % 2 == 1 for e in edges)
    assert all(a.instant_utc < b.instant_utc for a, b in zip(edges, edges[1:]))


@pytest.mark.parametrize('status,comparable', [
    ('future_utc_assumption', False),
    ('historical_clock_unresolved', False),
    ('modern_utc', False),
])
def test_jie_edges_from_reviewed_rejects_unapproved_clocks(status, comparable):
    terms = make_reviewed_terms(2040, clock_status=status, comparable=comparable)
    with pytest.raises(SazuError) as exc:
        jie_edges_from_reviewed(terms)
    assert exc.value.code == 'RELEASE_NOT_APPROVED'


def test_jie_edges_from_reviewed_rejects_skipped_month_and_source_conflict():
    terms = make_reviewed_terms(2024)
    missing_mar = tuple(t for t in terms if t.kasi_id != 3)
    with pytest.raises(SazuError) as exc:
        jie_edges_from_reviewed(missing_mar)
    assert exc.value.code == 'SOURCE_NOT_AVAILABLE'

    e1 = make_jie_edges(2024, 2024, source_sha256='a' * 64)
    e2 = make_jie_edges(2025, 2025, source_sha256='b' * 64)
    with pytest.raises(SazuError) as exc:
        calculate_exact_chart(
            datetime(2024, 6, 1, 3, 0, tzinfo=UTC),
            'Asia/Seoul',
            e1 + e2,
            RULESET_MIDNIGHT,
        )
    assert exc.value.code == 'SOURCE_CONFLICT'


# 3. Year & Month Pillar Exact Transitions (오호둔법)
def test_lichun_and_xiaohan_exact_boundaries():
    edges = make_jie_edges(2024, 2025)
    lichun_2024 = next(e.instant_utc for e in edges if e.event_year == 2024 and e.term_id == 1)
    xiaohan_2025 = next(e.instant_utc for e in edges if e.event_year == 2025 and e.term_id == 23)
    lichun_2025 = next(e.instant_utc for e in edges if e.event_year == 2025 and e.term_id == 1)

    before_l24 = calculate_exact_chart(lichun_2024 - timedelta(microseconds=1), 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    at_l24 = calculate_exact_chart(lichun_2024, 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    assert before_l24.year.name == '계묘' and before_l24.month.name == '을축'
    assert at_l24.year.name == '갑진' and at_l24.month.name == '병인'

    before_x25 = calculate_exact_chart(xiaohan_2025 - timedelta(microseconds=1), 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    at_x25 = calculate_exact_chart(xiaohan_2025, 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    assert before_x25.year.name == '갑진' and before_x25.month.name == '병자'
    assert at_x25.year.name == '갑진' and at_x25.month.name == '정축'

    at_l25 = calculate_exact_chart(lichun_2025, 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    assert at_l25.year.name == '을사' and at_l25.month.name == '무인'


@pytest.mark.parametrize('solar_year,expected_year,expected_yin_month', [
    (2024, '갑진', '병인'),  # 갑/기 -> 병인
    (2025, '을사', '무인'),  # 을/경 -> 무인
    (2026, '병오', '경인'),  # 병/신 -> 경인
    (2027, '정미', '임인'),  # 정/임 -> 임인
    (2028, '무신', '갑인'),  # 무/계 -> 갑인
])
def test_five_tiger_month_stems_across_all_12_months(solar_year, expected_year, expected_yin_month):
    edges = make_jie_edges(solar_year, solar_year + 1)
    year_edges = [e for e in edges if (e.event_year == solar_year and e.term_id != 23)
                  or (e.event_year == solar_year + 1 and e.term_id == 23)]
    assert len(year_edges) == 12
    prev_month_index = None
    for offset, edge in enumerate(year_edges):
        chart = calculate_exact_chart(edge.instant_utc + timedelta(minutes=1), 'Asia/Seoul', edges, RULESET_MIDNIGHT)
        assert chart.year.name == expected_year
        if offset == 0:
            assert chart.month.name == expected_yin_month
        else:
            assert chart.month.index == (prev_month_index + 1) % 60
        prev_month_index = chart.month.index


# 4. Timezone Invariance around Dec 31 / Jan 1
def test_timezone_invariance_across_new_year_boundary():
    # Minimal edges: 2024 입춘..대설 + 2025 소한 (12 edges total, NO 2025 입춘 yet)
    edges_2024_solar_year = tuple(
        e for e in make_jie_edges(2024, 2025)
        if (e.event_year == 2024 and e.term_id >= 1) or (e.event_year == 2025 and e.term_id == 23)
    )
    instant = datetime(2025, 1, 1, 1, 0, tzinfo=UTC)
    seoul = calculate_exact_chart(instant, 'Asia/Seoul', edges_2024_solar_year, RULESET_MIDNIGHT)
    ny = calculate_exact_chart(instant, 'America/New_York', edges_2024_solar_year, RULESET_MIDNIGHT)
    kiritimati = calculate_exact_chart(instant, 'Pacific/Kiritimati', edges_2024_solar_year, RULESET_MIDNIGHT)

    assert seoul.local_wall.year == 2025
    assert ny.local_wall.year == 2024
    assert kiritimati.local_wall.year == 2025
    assert seoul.year == ny.year == kiritimati.year
    assert seoul.month == ny.month == kiritimati.month
    assert seoul.lichun_boundary_utc == ny.lichun_boundary_utc == kiritimati.lichun_boundary_utc
    assert seoul.year.name == '갑진' and seoul.month.name == '병자'


# 5. Named Ruleset Boundary Verification (midnight / zi23 / yazi + 5-rat hour stem)
def test_three_rulesets_across_23_and_00_boundaries():
    edges = make_jie_edges(2024, 2024)
    # 2024-06-10 is 을사(41), 2024-06-11 is 병오(42).
    # 을 -> 병자 hour at 00:xx (22:xx is 을해); 병 -> 무자 hour at 00:xx.
    cases = [
        (time(22, 59, 59), {
            RULESET_MIDNIGHT: ('을사', '정해'),
            RULESET_ZI23: ('을사', '정해'),
            pillars.RULESET_YAZI: ('을사', '정해'),
        }),
        (time(23, 0, 0), {
            RULESET_MIDNIGHT: ('을사', '병자'),
            RULESET_ZI23: ('병오', '무자'),
            pillars.RULESET_YAZI: ('을사', '무자'),
        }),
        (time(23, 59, 59), {
            RULESET_MIDNIGHT: ('을사', '병자'),
            RULESET_ZI23: ('병오', '무자'),
            pillars.RULESET_YAZI: ('을사', '무자'),
        }),
        (time(0, 0, 0), {
            RULESET_MIDNIGHT: ('병오', '무자'),
            RULESET_ZI23: ('병오', '무자'),
            pillars.RULESET_YAZI: ('병오', '무자'),
        }),
        (time(1, 0, 0), {
            RULESET_MIDNIGHT: ('병오', '기축'),
            RULESET_ZI23: ('병오', '기축'),
            pillars.RULESET_YAZI: ('병오', '기축'),
        }),
    ]
    for local_t, expectations in cases:
        base_d = date(2024, 6, 10) if local_t.hour >= 22 else date(2024, 6, 11)
        inst = datetime.combine(base_d, local_t, tzinfo=KST).astimezone(UTC)
        for ruleset_id, (exp_day, exp_hour) in expectations.items():
            chart = calculate_exact_chart(inst, 'Asia/Seoul', edges, ruleset_id)
            assert (chart.day.name, chart.hour.name) == (exp_day, exp_hour), (local_t, ruleset_id)
            assert chart.clock_basis == 'local_civil_wall_clock'


@pytest.mark.parametrize('d,expected_day,expected_zi_hour', [
    (date(2024, 1, 1), '갑자', '갑자'),  # 갑/기 -> 갑자
    (date(2024, 1, 2), '을축', '병자'),  # 을/경 -> 병자
    (date(2024, 1, 3), '병인', '무자'),  # 병/신 -> 무자
    (date(2024, 1, 4), '정묘', '경자'),  # 정/임 -> 경자
    (date(2024, 1, 5), '무진', '임자'),  # 무/계 -> 임자
])
def test_five_rat_hour_stems(d, expected_day, expected_zi_hour):
    edges = make_jie_edges(2023, 2024)
    inst = datetime.combine(d, time(0, 30), tzinfo=KST).astimezone(UTC)
    chart = calculate_exact_chart(inst, 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    assert chart.day.name == expected_day
    assert chart.hour.name == expected_zi_hour


def test_2050_new_years_eve_23h_supported_under_all_rulesets():
    edges = make_jie_edges(2050, 2051)
    inst = datetime(2050, 12, 31, 23, 30, tzinfo=KST).astimezone(UTC)
    m = calculate_exact_chart(inst, 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    z = calculate_exact_chart(inst, 'Asia/Seoul', edges, RULESET_ZI23)
    y = calculate_exact_chart(inst, 'Asia/Seoul', edges, pillars.RULESET_YAZI)
    assert (m.day.name, m.hour.name) == ('을유', '병자')
    assert (z.day.name, z.hour.name) == ('병술', '무자')
    assert (y.day.name, y.hour.name) == ('을유', '무자')


# 6. Immutability & Deterministic Serialization
def test_visible_elements_immutable_and_canonical():
    edges = make_jie_edges(2024, 2024)
    inst = datetime(2024, 6, 10, 12, 0, tzinfo=KST).astimezone(UTC)
    chart = calculate_exact_chart(inst, 'Asia/Seoul', edges, RULESET_MIDNIGHT)
    ve = chart.visible_elements
    assert isinstance(ve, pillars.VisibleElements)
    assert sum(ve.as_dict().values()) == 8
    hash(ve)
    with pytest.raises(FrozenInstanceError):
        ve.목 = 9  # type: ignore[misc]
    serialized = json.loads(canonical_json(chart))
    assert list(serialized['visible_elements'].keys()) == ['금', '목', '수', '토', '화']
    assert serialized['production_authorized'] is False


# 7. Exact Uncertain Interval Partitioning & Trace
def test_instant_normal_and_dst_fold_and_gap():
    edges_2024 = make_jie_edges(2024, 2024)
    normal = pillars.calculate_birth_candidates(
        TimeInput(date(2024, 6, 10), 'Asia/Seoul', 'instant', time(12, 0)),
        edges_2024,
        RULESET_MIDNIGHT,
    )
    assert len(normal.candidates) == 1
    assert len(normal.windows) == 1
    assert normal.certainty == pillars.PillarCertainty(True, True, True, True)
    assert normal.transitions_crossed == ()
    assert normal.production_authorized is False

    # Gap rejection
    edges_1988 = make_jie_edges(1988, 1988)
    with pytest.raises(SazuError) as exc:
        pillars.calculate_birth_candidates(
            TimeInput(date(1988, 5, 8), 'Asia/Seoul', 'instant', time(2, 30)),
            edges_1988,
            RULESET_MIDNIGHT,
        )
    assert exc.value.code == 'NONEXISTENT_LOCAL_TIME'

    # Seoul 1988-10-09 02:30 fold straddling synthetic 한로 at 17:00Z
    hanro_mid_fold = datetime(1988, 10, 8, 17, 0, tzinfo=UTC)
    edges_fold = make_jie_edges(1988, 1988, overrides={(1988, 17): hanro_mid_fold})
    res_fold = pillars.calculate_birth_candidates(
        TimeInput(date(1988, 10, 9), 'Asia/Seoul', 'instant', time(2, 30)),
        edges_fold,
        RULESET_MIDNIGHT,
    )
    assert 'AMBIGUOUS_LOCAL_TIME' in res_fold.warnings
    assert len(res_fold.windows) == 2
    assert len(res_fold.candidates) == 2
    assert res_fold.certainty == pillars.PillarCertainty(True, False, True, True)
    assert {c.month.name for c in res_fold.candidates} == {'신유', '임술'}

    # Keep calculate_instant_candidates compatible
    inst_res = calculate_instant_candidates(
        TimeInput(date(2026, 11, 1), 'America/New_York', 'instant', time(1, 30)),
        make_jie_edges(2026, 2026),
        RULESET_MIDNIGHT,
    )
    assert len(inst_res.charts) == 2 and 'AMBIGUOUS_LOCAL_TIME' in inst_res.warnings


def test_minute_bucket_straddling_lichun_splits_at_exact_second():
    edges = make_jie_edges(2024, 2024)
    # Synthetic 입춘 is 2024-02-04 11:14:32 KST -> minute_bucket [11:14:00, 11:15:00)
    res = pillars.calculate_birth_candidates(
        TimeInput(date(2024, 2, 4), 'Asia/Seoul', 'minute_bucket', time(11, 14)),
        edges,
        RULESET_MIDNIGHT,
    )
    assert len(res.windows) == 2
    assert len(res.candidates) == 2
    assert res.certainty == pillars.PillarCertainty(False, False, True, True)
    lichun_utc = datetime(2024, 2, 4, 2, 14, 32, tzinfo=UTC)
    assert res.windows[0].interval.start == datetime(2024, 2, 4, 2, 14, 0, tzinfo=UTC)
    assert res.windows[0].interval.end == lichun_utc
    assert res.windows[1].interval.start == lichun_utc
    assert res.windows[1].interval.end == datetime(2024, 2, 4, 2, 15, 0, tzinfo=UTC)
    assert any(t.kind == 'jie_boundary' and t.changed_pillars == ('year', 'month')
               for t in res.transitions_crossed)


def test_rounded_minute_straddling_2300_and_0000_depends_on_ruleset():
    edges = make_jie_edges(2024, 2024)
    req_23 = TimeInput(date(2024, 6, 10), 'Asia/Seoul', 'rounded_minute', time(23, 0))
    m23 = pillars.calculate_birth_candidates(req_23, edges, RULESET_MIDNIGHT)
    z23 = pillars.calculate_birth_candidates(req_23, edges, RULESET_ZI23)
    y23 = pillars.calculate_birth_candidates(req_23, edges, pillars.RULESET_YAZI)
    assert len(m23.candidates) == 2 and m23.certainty.day_fixed and not m23.certainty.hour_fixed
    assert len(z23.candidates) == 2 and not z23.certainty.day_fixed and not z23.certainty.hour_fixed
    assert len(y23.candidates) == 2 and y23.certainty.day_fixed and not y23.certainty.hour_fixed

    req_00 = TimeInput(date(2024, 6, 11), 'Asia/Seoul', 'rounded_minute', time(0, 0))
    m00 = pillars.calculate_birth_candidates(req_00, edges, RULESET_MIDNIGHT)
    z00 = pillars.calculate_birth_candidates(req_00, edges, RULESET_ZI23)
    y00 = pillars.calculate_birth_candidates(req_00, edges, pillars.RULESET_YAZI)
    assert len(m00.candidates) == 2 and not m00.certainty.day_fixed and not m00.certainty.hour_fixed
    assert len(z00.candidates) == 1 and z00.certainty.day_fixed and z00.certainty.hour_fixed
    assert len(y00.candidates) == 2 and not y00.certainty.day_fixed and y00.certainty.hour_fixed


def test_unknown_birth_time_across_rulesets_and_lichun():
    edges = make_jie_edges(2024, 2024)
    # Normal day (2024-06-10)
    req = TimeInput(date(2024, 6, 10), 'Asia/Seoul', 'unknown')
    m = pillars.calculate_birth_candidates(req, edges, RULESET_MIDNIGHT)
    z = pillars.calculate_birth_candidates(req, edges, RULESET_ZI23)
    y = pillars.calculate_birth_candidates(req, edges, pillars.RULESET_YAZI)

    assert m.certainty == pillars.PillarCertainty(True, True, True, False)
    assert len(m.candidates) == 12
    assert len(m.windows) == 13  # 00-01 and 23-24 are separate windows coalesced in candidate 0
    assert len(m.candidates[0].windows) == 2

    assert z.certainty == pillars.PillarCertainty(True, True, False, False)
    assert len(z.candidates) == 13

    assert y.certainty == pillars.PillarCertainty(True, True, True, False)
    assert len(y.candidates) == 13

    # Lichun day (2024-02-04)
    req_lichun = TimeInput(date(2024, 2, 4), 'Asia/Seoul', 'unknown')
    res_l = pillars.calculate_birth_candidates(req_lichun, edges, RULESET_MIDNIGHT)
    assert res_l.certainty == pillars.PillarCertainty(False, False, True, False)
    assert any(t.kind == 'jie_boundary' for t in res_l.transitions_crossed)


def test_unknown_birth_time_on_seoul_historical_dst_and_offset_jump():
    # 1988-05-08: DST spring-forward gap 02:00..03:00 (23 real hours)
    edges_1988 = make_jie_edges(1988, 1988, clock_status='modern_utc')
    res_88 = pillars.calculate_birth_candidates(
        TimeInput(date(1988, 5, 8), 'Asia/Seoul', 'unknown'),
        edges_1988,
        RULESET_MIDNIGHT,
    )
    assert 'PARTIAL_LOCAL_GAP' in res_88.warnings
    total_sec_88 = sum((w.interval.end - w.interval.start).total_seconds() for w in res_88.windows)
    assert total_sec_88 == 23 * 3600
    assert any(t.kind == 'timezone_transition' for t in res_88.transitions_crossed)

    # 1954-03-20: historical -30 min shift 23:59:59+09:00 -> 23:30:00+08:30 (24.5 real hours)
    edges_1954 = make_jie_edges(1954, 1954, clock_status='historical_utc')
    res_54 = pillars.calculate_birth_candidates(
        TimeInput(date(1954, 3, 20), 'Asia/Seoul', 'unknown'),
        edges_1954,
        RULESET_MIDNIGHT,
    )
    assert 'AMBIGUOUS_LOCAL_TIME' in res_54.warnings
    total_sec_54 = sum((w.interval.end - w.interval.start).total_seconds() for w in res_54.windows)
    assert total_sec_54 == 24.5 * 3600
    assert any(t.kind == 'timezone_transition' for t in res_54.transitions_crossed)


def test_interval_end_inclusive_at_exact_boundary():
    edges = make_jie_edges(2024, 2024)
    # Ends right at synthetic 입춘 11:14:32 KST, inclusive=True
    res = pillars.calculate_birth_candidates(
        TimeInput(
            date(2024, 2, 4),
            'Asia/Seoul',
            'interval',
            time(11, 14, 0),
            datetime(2024, 2, 4, 11, 14, 32),
            start_inclusive=True,
            end_inclusive=True,
        ),
        edges,
        RULESET_MIDNIGHT,
    )
    assert len(res.windows) == 2
    assert res.windows[0].interval.end_inclusive is False
    assert res.windows[1].interval.is_point
    assert res.windows[1].chart.year.name == '갑진'
    serialized = json.loads(canonical_json(res))
    assert serialized['production_authorized'] is False
    assert serialized['request']['precision'] == 'interval'


# 8. Lunar Leap-Unknown Integration
def test_calendar_birth_candidates_leap_unknown():
    edges = make_jie_edges(2017, 2017)
    res = pillars.calculate_calendar_birth_candidates(
        CalendarInput(kind='korean_lunar', year=2017, month=5, day=1, leap='unknown'),
        'Asia/Seoul',
        'unknown',
        edges,
        RULESET_MIDNIGHT,
    )
    assert res.production_authorized is False
    assert len(res.calendar.candidates) == 2
    assert len(res.branches) == 2
    assert res.branches[0].calendar_date.is_leap is False
    assert res.branches[1].calendar_date.is_leap is True
    assert res.branches[0].result.certainty.day_fixed is True
    assert res.branches[1].result.certainty.day_fixed is True
    assert res.branches[0].result.candidates[0].day != res.branches[1].result.candidates[0].day

    with pytest.raises(SazuError) as exc:
        pillars.calculate_calendar_birth_candidates(
            CalendarInput(kind='korean_lunar', year=2017, month=5, day=1, leap='unknown'),
            'Asia/Seoul',
            'interval',
            edges,
            RULESET_MIDNIGHT,
            local_time=time(12, 0),
            end_local=datetime(2017, 5, 26, 14, 0),
        )
    assert exc.value.code == 'INVALID_INPUT'


# 9. Comparison Helpers
def test_compare_rulesets_and_diff_charts():
    edges_v1 = make_jie_edges(2024, 2024, source_sha256='1' * 64)
    edges_v2 = make_jie_edges(2024, 2024, source_sha256='9' * 64)

    t_day = datetime(2024, 6, 10, 14, 0, tzinfo=KST).astimezone(UTC)
    cmp_day = pillars.compare_rulesets(t_day, 'Asia/Seoul', edges_v1)
    assert cmp_day.identical_across_rulesets is True
    assert cmp_day.differing_pillars == ()
    assert len(cmp_day.charts) == 3

    t_23 = datetime(2024, 6, 10, 23, 30, tzinfo=KST).astimezone(UTC)
    cmp_23 = pillars.compare_rulesets(t_23, 'Asia/Seoul', edges_v1)
    assert cmp_23.identical_across_rulesets is False
    assert cmp_23.differing_pillars == ('day', 'hour')

    c_v1 = calculate_exact_chart(t_day, 'Asia/Seoul', edges_v1, RULESET_MIDNIGHT)
    c_v2 = calculate_exact_chart(t_day, 'Asia/Seoul', edges_v2, RULESET_MIDNIGHT)
    diff_prov = pillars.diff_charts(c_v1, c_v2)
    assert diff_prov.changed_pillars == ()
    assert diff_prov.provenance_changed is True
    assert diff_prov.ruleset_changed is False

    c_23_m = calculate_exact_chart(t_23, 'Asia/Seoul', edges_v1, RULESET_MIDNIGHT)
    c_23_y = calculate_exact_chart(t_23, 'Asia/Seoul', edges_v1, pillars.RULESET_YAZI)
    diff_rule = pillars.diff_charts(c_23_m, c_23_y)
    assert diff_rule.changed_pillars == ('hour',)
    assert diff_rule.ruleset_changed is True
    assert diff_rule.provenance_changed is False


# 10. CLI Integration
def test_cli_pillars_and_compare_rulesets():
    edges = make_jie_edges(2017, 2017)
    edge_dicts = [
        {
            'event_year': e.event_year,
            'term_id': e.term_id,
            'instant_utc': e.instant_utc.isoformat().replace('+00:00', 'Z'),
            'source_sha256': e.source_sha256,
            'ephemeris_model_id': e.ephemeris_model_id,
            'clock_model_id': e.clock_model_id,
            'clock_status': e.clock_status,
        }
        for e in edges
    ]
    proc, body = invoke_cli('pillars', {
        'calendar_input': {
            'kind': 'korean_lunar',
            'year': 2017,
            'month': 5,
            'day': 1,
            'leap': 'unknown',
            'zone': 'Asia/Seoul',
            'precision': 'unknown',
        },
        'jie_edges': edge_dicts,
        'ruleset_id': RULESET_MIDNIGHT,
    })
    assert proc.returncode == 0 and proc.stderr == b''
    assert body['ok'] is True and body['production_authorized'] is False
    assert len(body['result']['branches']) == 2
    assert digest(body) == digest(json.loads(proc.stdout))

    proc_time, body_time = invoke_cli('pillars', {
        'time_input': {
            'local_date': '2017-05-26',
            'zone': 'Asia/Seoul',
            'precision': 'minute_bucket',
            'local_time': '23:30',
        },
        'jie_edges': edge_dicts,
        'ruleset_id': pillars.RULESET_YAZI,
    })
    assert proc_time.returncode == 0 and body_time['ok'] is True
    assert body_time['production_authorized'] is False
    assert len(body_time['result']['candidates']) == 1

    proc_cmp, body_cmp = invoke_cli('compare-rulesets', {
        'instant_utc': '2017-05-26T14:30:00Z',
        'zone': 'Asia/Seoul',
        'jie_edges': edge_dicts,
    })
    assert proc_cmp.returncode == 0 and body_cmp['ok'] is True
    assert body_cmp['production_authorized'] is False
    assert body_cmp['result']['differing_pillars'] == ['day', 'hour']

    proc_bad, body_bad = invoke_cli('pillars', {
        'time_input': {
            'local_date': '2017-05-26',
            'zone': 'Asia/Seoul',
            'precision': 'instant',
            'local_time': '12:00',
        },
        'jie_edges': edge_dicts,
        'ruleset_id': RULESET_MIDNIGHT,
        'secret': 'PRIVATE-BIRTH-MARKER',
    })
    assert proc_bad.returncode == 2 and body_bad['ok'] is False
    assert b'PRIVATE-BIRTH-MARKER' not in proc_bad.stdout
