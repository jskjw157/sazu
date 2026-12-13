"""S2 four-pillars *research* engine with explicit rulesets and pinned S1 inputs.

No fortune API, hidden midnight/noon defaults, or publication approval.
Solar jie times are inputs, never fitted to published minute cells here.
"""
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from .calendar import CalendarDate, CalendarInput, CalendarResult, convert_calendar
from .contracts import UtcInterval, strict_int, utc_datetime, valid_hash
from .errors import require
from .solar_terms import TERMS
from .temporal import TimeInput, _points, normalize_time
from .tzif import PinnedZone, load_zone

RULESET_MIDNIGHT = 's2-civil-midnight-v1'
RULESET_ZI23 = 's2-civil-zi23-v1'
RULESET_YAZI = 's2-civil-yazi-v1'
DEFAULT_RULESETS = (RULESET_MIDNIGHT, RULESET_ZI23, RULESET_YAZI)
_RULESETS = frozenset(DEFAULT_RULESETS)
CLOCK_BASIS_CIVIL = 'local_civil_wall_clock'
_EVIDENCE_LEVEL = 'rules_applied_to_unapproved_term_candidates'
_PILLAR_NAMES = ('year', 'month', 'day', 'hour')

_STEMS = tuple('갑을병정무기경신임계')
_BRANCHES = tuple('자축인묘진사오미신유술해')
_ELEMENT_NAMES = ('목', '화', '토', '금', '수')
_BRANCH_ELEMENTS = ('수', '토', '목', '목', '토', '화',
                    '화', '토', '금', '금', '토', '수')
_DAY_ANCHOR = date(2000, 1, 1)
_DAY_ANCHOR_INDEX = 54  # 戊午. Independent cross-check: 1984-02-02 is 丙寅.
_DAY_PILLAR_MIN = date(1900, 1, 1)
_DAY_PILLAR_MAX = date(2051, 1, 1)
_FIXED_KST = timezone(timedelta(hours=9))
_CIVIL_BOUNDARY_HOURS = (0, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19, 21, 23)


@dataclass(frozen=True)
class CyclePillar:
    """One sexagenary stem-branch pair in [0, 59]."""

    index: int

    def __post_init__(self) -> None:
        require(strict_int(self.index, 0, 59))

    @property
    def stem_index(self) -> int:
        return self.index % 10

    @property
    def branch_index(self) -> int:
        return self.index % 12

    @property
    def name(self) -> str:
        return _STEMS[self.stem_index] + _BRANCHES[self.branch_index]

    @property
    def stem_element(self) -> str:
        return _ELEMENT_NAMES[self.stem_index // 2]

    @property
    def branch_primary_element(self) -> str:
        return _BRANCH_ELEMENTS[self.branch_index]


@dataclass(frozen=True)
class VisibleElements:
    """Immutable visible five-element counts across the 8 stem+branch characters."""

    목: int
    화: int
    토: int
    금: int
    수: int

    def __post_init__(self) -> None:
        values = (self.목, self.화, self.토, self.금, self.수)
        require(all(strict_int(v, 0, 8) for v in values) and sum(values) == 8)

    def as_dict(self) -> dict[str, int]:
        return {'목': self.목, '화': self.화, '토': self.토, '금': self.금, '수': self.수}


def sexagenary_pillar(index: int) -> CyclePillar:
    """Return the normalized sexagenary pillar for any bounded integer index."""
    require(type(index) is int and -10**9 <= index <= 10**9)
    return CyclePillar(index % 60)


def day_pillar(local_calendar_date: date) -> CyclePillar:
    """Gregorian civil-date day pillar; no implied 23:00 policy."""
    require(type(local_calendar_date) is date)
    require(_DAY_PILLAR_MIN <= local_calendar_date <= _DAY_PILLAR_MAX, 'UNSUPPORTED_RANGE')
    return sexagenary_pillar(_DAY_ANCHOR_INDEX + (local_calendar_date - _DAY_ANCHOR).days)


def _from_pair(stem_index: int, branch_index: int) -> CyclePillar:
    require(strict_int(stem_index, 0, 9) and strict_int(branch_index, 0, 11)
            and stem_index % 2 == branch_index % 2)
    for value in range(60):
        if value % 10 == stem_index and value % 12 == branch_index:
            return CyclePillar(value)
    raise AssertionError('Unreachable sexagenary parity')


@dataclass(frozen=True)
class JieBoundary:
    """One provenance-bound solar jie boundary instant used as S2 input."""

    event_year: int
    term_id: int
    instant_utc: datetime
    source_sha256: str
    ephemeris_model_id: str
    clock_model_id: str
    clock_status: str
    production_authorized: bool = False

    def __post_init__(self) -> None:
        require(strict_int(self.event_year, 1900, 2051)
                and strict_int(self.term_id, 1, 23) and self.term_id % 2 == 1)
        require(utc_datetime(self.instant_utc))
        require(self.instant_utc.astimezone(_FIXED_KST).year == self.event_year)
        require(valid_hash(self.source_sha256)
                and valid_hash(self.ephemeris_model_id)
                and valid_hash(self.clock_model_id))
        require(type(self.clock_status) is str and self.clock_status in
                {'modern_utc', 'historical_utc', 'future_utc_assumption',
                 'historical_clock_unresolved'})
        require(self.production_authorized is False)
        require(TERMS[self.term_id - 1].is_month_boundary)


@dataclass(frozen=True)
class FourPillars:
    """Deterministic four-pillar chart for a single exact UTC instant."""

    year: CyclePillar
    month: CyclePillar
    day: CyclePillar
    hour: CyclePillar
    instant_utc: datetime
    local_wall: datetime
    ruleset_id: str
    tzdata_version: str
    zone_sha256: str
    source_sha256: str
    ephemeris_model_id: str
    clock_model_id: str
    lichun_boundary_utc: datetime
    month_boundary_utc: datetime
    next_month_boundary_utc: datetime
    month_boundary_term_id: int
    visible_elements: VisibleElements
    clock_basis: str = CLOCK_BASIS_CIVIL
    evidence_level: str = _EVIDENCE_LEVEL
    production_authorized: bool = False


@dataclass(frozen=True)
class ChartCandidates:
    """Exact-instant candidate charts when local time has a DST fold."""

    charts: tuple[FourPillars, ...]
    warnings: tuple[str, ...]
    precision: str
    ruleset_id: str
    production_authorized: bool = False


@dataclass(frozen=True)
class TransitionTrace:
    """Boundary crossed inside an uncertain birth interval."""

    instant_utc: datetime
    kind: str
    detail: str
    changed_pillars: tuple[str, ...]


@dataclass(frozen=True)
class PillarCertainty:
    """Indicates which pillars remain invariant across all candidate windows."""

    year_fixed: bool
    month_fixed: bool
    day_fixed: bool
    hour_fixed: bool


@dataclass(frozen=True)
class ChartWindow:
    """Maximal contiguous UTC window sharing the same four-pillar result."""

    interval: UtcInterval
    sample_utc: datetime
    chart: FourPillars


@dataclass(frozen=True)
class CandidateChartGroup:
    """Distinct four-pillar outcome with all UTC windows that produce it."""

    year: CyclePillar
    month: CyclePillar
    day: CyclePillar
    hour: CyclePillar
    visible_elements: VisibleElements
    windows: tuple[UtcInterval, ...]
    sample_chart: FourPillars


@dataclass(frozen=True)
class BirthTimeSummary:
    """Canonical-JSON-safe summary of a validated TimeInput."""

    local_date: date
    zone: str
    precision: str
    local_time: str | None = None
    end_local: str | None = None
    start_inclusive: bool = True
    end_inclusive: bool = False
    fold: int | None = None

    @classmethod
    def from_time_input(cls, request: TimeInput) -> 'BirthTimeSummary':
        return cls(
            local_date=request.local_date,
            zone=request.zone,
            precision=request.precision,
            local_time=request.local_time.isoformat() if request.local_time else None,
            end_local=request.end_local.isoformat() if request.end_local else None,
            start_inclusive=request.start_inclusive,
            end_inclusive=request.end_inclusive,
            fold=request.fold,
        )


@dataclass(frozen=True)
class UncertainChartResult:
    """Complete partitioned four-pillar candidates and transition trace for a TimeInput."""

    request: BirthTimeSummary
    ruleset_id: str
    clock_basis: str
    tzdata_version: str
    iana_version: str
    zone_sha256: str
    warnings: tuple[str, ...]
    certainty: PillarCertainty
    candidates: tuple[CandidateChartGroup, ...]
    windows: tuple[ChartWindow, ...]
    transitions_crossed: tuple[TransitionTrace, ...]
    evidence_level: str = _EVIDENCE_LEVEL
    production_authorized: bool = False


@dataclass(frozen=True)
class CalendarChartBranch:
    """Four-pillar candidates for one concrete solar date produced by calendar conversion."""

    calendar_date: CalendarDate
    result: UncertainChartResult


@dataclass(frozen=True)
class CalendarChartCandidates:
    """Four-pillar results across all calendar candidates (including leap=unknown)."""

    calendar: CalendarResult
    branches: tuple[CalendarChartBranch, ...]
    ruleset_id: str
    production_authorized: bool = False


@dataclass(frozen=True)
class RulesetComparison:
    """Comparison of named rulesets at one exact UTC instant and timezone."""

    instant_utc: datetime
    zone: str
    rulesets: tuple[str, ...]
    charts: tuple[FourPillars, ...]
    identical_across_rulesets: bool
    differing_pillars: tuple[str, ...]
    production_authorized: bool = False


@dataclass(frozen=True)
class ChartDiff:
    """Structured pillar and provenance difference between two FourPillars charts."""

    changed_pillars: tuple[str, ...]
    visible_elements_changed: bool
    ruleset_changed: bool
    provenance_changed: bool
    before_ruleset_id: str
    after_ruleset_id: str
    before_provenance: tuple[str, str, str]
    after_provenance: tuple[str, str, str]
    production_authorized: bool = False


def _review_jie(edges: tuple[JieBoundary, ...],
                instant: datetime) -> tuple[JieBoundary, JieBoundary, JieBoundary, int]:
    require(type(edges) is tuple and 3 <= len(edges) <= 72
            and all(type(edge) is JieBoundary for edge in edges))
    require(all(e.clock_status in {'modern_utc', 'historical_utc'} for e in edges),
            'RELEASE_NOT_APPROVED')
    provenance = {(e.source_sha256, e.ephemeris_model_id, e.clock_model_id) for e in edges}
    require(len(provenance) == 1, 'SOURCE_CONFLICT')
    times = [e.instant_utc for e in edges]
    require(all(a < b for a, b in zip(times, times[1:])), 'DATA_INTEGRITY_FAILED')
    require(len({(e.event_year, e.term_id) for e in edges}) == len(edges),
            'DATA_INTEGRITY_FAILED')
    # IDs 1,3,...23 denote the 12 jie. Adjacent months must be contiguous.
    require(all((n.term_id - p.term_id) % 24 == 2 for p, n in zip(edges, edges[1:])),
            'SOURCE_NOT_AVAILABLE')
    rank = bisect_right(times, instant)
    require(0 < rank < len(edges), 'SOURCE_NOT_AVAILABLE')
    current = edges[rank - 1]
    next_month = edges[rank]
    matching_lichun = [e for e in edges if e.event_year == current.event_year and e.term_id == 1]
    require(len(matching_lichun) == 1, 'SOURCE_NOT_AVAILABLE')
    lichun = matching_lichun[0]
    # term_id 23 (소한) falls in January before that event_year's 입춘, so its
    # solar year is event_year - 1 regardless of caller timezone wall.year.
    solar_year = current.event_year - 1 if current.term_id == 23 else current.event_year
    expected = lichun.event_year if instant >= lichun.instant_utc else lichun.event_year - 1
    require(solar_year == expected, 'DATA_INTEGRITY_FAILED')
    return current, next_month, lichun, solar_year


def _visible_elements(pillars: tuple[CyclePillar, ...]) -> VisibleElements:
    counts = {name: 0 for name in _ELEMENT_NAMES}
    for pillar in pillars:
        counts[pillar.stem_element] += 1
        counts[pillar.branch_primary_element] += 1
    return VisibleElements(**counts)


def _pillar_key(chart: FourPillars) -> tuple[CyclePillar, CyclePillar, CyclePillar, CyclePillar]:
    return (chart.year, chart.month, chart.day, chart.hour)


def _changed_pillars(before: FourPillars, after: FourPillars) -> tuple[str, ...]:
    return tuple(name for name in _PILLAR_NAMES if getattr(before, name) != getattr(after, name))


def _validate_ruleset(ruleset_id: object) -> str:
    require(type(ruleset_id) is str and ruleset_id in _RULESETS)
    return ruleset_id


def calculate_exact_chart(instant_utc: datetime, zone: str,
                          jie_edges: tuple[JieBoundary, ...],
                          ruleset_id: str) -> FourPillars:
    """Four stems+branches at one exact absolute instant, not an S1 time bucket.

    All computed boundaries are model instants, not independently approved
    physical truth. The output can never be promoted to production by caller.
    """
    require(utc_datetime(instant_utc))
    ruleset = _validate_ruleset(ruleset_id)
    pinned = load_zone(zone)
    wall = instant_utc.astimezone(pinned.zone)
    require(1901 <= wall.year <= 2050, 'UNSUPPORTED_RANGE')
    current, next_month, lichun, solar_year = _review_jie(jie_edges, instant_utc)
    year = sexagenary_pillar(solar_year - 1984)
    month_offset = (current.term_id - 1) // 2
    month_stem = (2 + 2 * (year.stem_index % 5) + month_offset) % 10
    month_branch = (2 + month_offset) % 12
    month = _from_pair(month_stem, month_branch)

    day_date = wall.date()
    if ruleset == RULESET_ZI23 and wall.hour == 23:
        day_date += timedelta(days=1)
    day = day_pillar(day_date)

    hour_stem_basis = day_pillar(wall.date() + timedelta(days=1)) if (
        ruleset == RULESET_YAZI and wall.hour == 23
    ) else day
    hour_branch = ((wall.hour + 1) // 2) % 12
    hour_stem = (2 * (hour_stem_basis.stem_index % 5) + hour_branch) % 10
    hour = _from_pair(hour_stem, hour_branch)

    pillars = (year, month, day, hour)
    wall_offset = wall.utcoffset()
    serializable_wall = wall if wall_offset is None else wall.replace(tzinfo=timezone(wall_offset))
    return FourPillars(year, month, day, hour, instant_utc, serializable_wall, ruleset,
                       pinned.version, pinned.sha256, current.source_sha256,
                       current.ephemeris_model_id, current.clock_model_id,
                       lichun.instant_utc, current.instant_utc,
                       next_month.instant_utc, current.term_id,
                       _visible_elements(pillars))


def calculate_instant_candidates(request: TimeInput,
                                 jie_edges: tuple[JieBoundary, ...],
                                 ruleset_id: str) -> ChartCandidates:
    """Fold ambiguity -> explicit candidate charts for instant inputs."""
    require(type(request) is TimeInput and request.precision == 'instant')
    ruleset = _validate_ruleset(ruleset_id)
    normalized = normalize_time(request)
    require(bool(normalized.intervals) and all(i.is_point for i in normalized.intervals))
    charts = tuple(calculate_exact_chart(i.start, normalized.zone, jie_edges, ruleset)
                   for i in normalized.intervals)
    return ChartCandidates(charts, normalized.warnings, normalized.precision, ruleset)


def _collect_boundary_events(interval: UtcInterval, pinned: PinnedZone,
                             jie_edges: tuple[JieBoundary, ...]) -> tuple[
                                 dict[datetime, list[tuple[str, str]]], list[tuple[str, str]]]:
    cut_map: dict[datetime, list[tuple[str, str]]] = {}
    end_events: list[tuple[str, str]] = []

    def add_event(instant: datetime, kind: str, detail: str) -> None:
        if interval.start < instant < interval.end:
            cut_map.setdefault(instant, []).append((kind, detail))
        elif interval.end_inclusive and instant == interval.end:
            end_events.append((kind, detail))

    for edge in jie_edges:
        add_event(edge.instant_utc, 'jie_boundary',
                  f'{edge.event_year}:{TERMS[edge.term_id - 1].name}')

    tz_end = interval.end + timedelta(microseconds=1) if interval.end_inclusive else interval.end
    for boundary in pinned.boundaries(interval.start, tz_end):
        add_event(boundary, 'timezone_transition', 'tzif_offset_change')

    start_date = interval.start.astimezone(pinned.zone).date() - timedelta(days=1)
    end_date = interval.end.astimezone(pinned.zone).date() + timedelta(days=1)
    cursor = start_date
    while cursor <= end_date:
        for hour in _CIVIL_BOUNDARY_HOURS:
            wall_dt = datetime(cursor.year, cursor.month, cursor.day, hour, 0)
            kind = 'day_boundary' if hour == 0 else 'civil_hour_boundary'
            detail = f'{cursor.isoformat()}T{hour:02d}:00'
            for pt in _points(wall_dt, pinned.zone):
                add_event(pt, kind, detail)
        cursor += timedelta(days=1)

    return cut_map, end_events


def _partition_interval(interval: UtcInterval, pinned: PinnedZone,
                        jie_edges: tuple[JieBoundary, ...],
                        ruleset_id: str) -> tuple[list[ChartWindow], list[TransitionTrace]]:
    if interval.is_point:
        chart = calculate_exact_chart(interval.start, pinned.zone.key, jie_edges, ruleset_id)
        return [ChartWindow(interval, interval.start, chart)], []

    cut_map, end_events = _collect_boundary_events(interval, pinned, jie_edges)
    points = [interval.start, *sorted(cut_map), interval.end]
    segments: list[ChartWindow] = []
    for idx in range(len(points) - 1):
        low, high = points[idx], points[idx + 1]
        low_inc = interval.start_inclusive if idx == 0 else True
        # S2 boundaries are right-continuous; when an open-left segment has only 1 us
        # span, low equals the open-left limit across (low, high).
        sample = low if low_inc or (high - low) < timedelta(microseconds=2) else low + (high - low) // 2
        chart = calculate_exact_chart(sample, pinned.zone.key, jie_edges, ruleset_id)
        segments.append(ChartWindow(UtcInterval(low, high, low_inc, False), sample, chart))

    traces: list[TransitionTrace] = []
    for idx in range(1, len(segments)):
        cut_instant = segments[idx].interval.start
        changed = _changed_pillars(segments[idx - 1].chart, segments[idx].chart)
        for kind, detail in cut_map[cut_instant]:
            if changed or kind in {'jie_boundary', 'timezone_transition'}:
                traces.append(TransitionTrace(cut_instant, kind, detail, changed))

    if interval.end_inclusive:
        end_chart = calculate_exact_chart(interval.end, pinned.zone.key, jie_edges, ruleset_id)
        last = segments[-1]
        end_changed = _changed_pillars(last.chart, end_chart)
        if not end_changed:
            segments[-1] = ChartWindow(
                UtcInterval(last.interval.start, last.interval.end,
                            last.interval.start_inclusive, True),
                last.sample_utc, last.chart,
            )
        else:
            segments.append(ChartWindow(
                UtcInterval(interval.end, interval.end, True, True),
                interval.end, end_chart,
            ))
        for kind, detail in end_events:
            if end_changed or kind in {'jie_boundary', 'timezone_transition'}:
                traces.append(TransitionTrace(interval.end, kind, detail, end_changed))

    coalesced: list[ChartWindow] = []
    for window in segments:
        if coalesced and _pillar_key(coalesced[-1].chart) == _pillar_key(window.chart):
            prev = coalesced[-1]
            coalesced[-1] = ChartWindow(
                UtcInterval(prev.interval.start, window.interval.end,
                            prev.interval.start_inclusive, window.interval.end_inclusive),
                prev.sample_utc, prev.chart,
            )
        else:
            coalesced.append(window)
    return coalesced, traces


def calculate_birth_candidates(request: TimeInput,
                               jie_edges: tuple[JieBoundary, ...],
                               ruleset_id: str) -> UncertainChartResult:
    """Partition all normalized UTC intervals at exact boundaries without sampling."""
    require(type(request) is TimeInput)
    ruleset = _validate_ruleset(ruleset_id)
    normalized = normalize_time(request)
    pinned = load_zone(normalized.zone)

    # Validate jie_edges eagerly even for single-point paths.
    windows: list[ChartWindow] = []
    traces: list[TransitionTrace] = []
    for interval in normalized.intervals:
        part_windows, part_traces = _partition_interval(interval, pinned, jie_edges, ruleset)
        windows.extend(part_windows)
        traces.extend(part_traces)

    grouped_windows: dict[tuple[CyclePillar, ...], list[ChartWindow]] = {}
    for window in windows:
        grouped_windows.setdefault(_pillar_key(window.chart), []).append(window)

    candidates = tuple(
        CandidateChartGroup(
            year=group[0].chart.year,
            month=group[0].chart.month,
            day=group[0].chart.day,
            hour=group[0].chart.hour,
            visible_elements=group[0].chart.visible_elements,
            windows=tuple(w.interval for w in group),
            sample_chart=group[0].chart,
        )
        for group in grouped_windows.values()
    )
    certainty = PillarCertainty(
        year_fixed=len({c.year for c in candidates}) == 1,
        month_fixed=len({c.month for c in candidates}) == 1,
        day_fixed=len({c.day for c in candidates}) == 1,
        hour_fixed=len({c.hour for c in candidates}) == 1,
    )
    return UncertainChartResult(
        request=BirthTimeSummary.from_time_input(request),
        ruleset_id=ruleset,
        clock_basis=CLOCK_BASIS_CIVIL,
        tzdata_version=normalized.tzdata_version,
        iana_version=normalized.iana_version,
        zone_sha256=normalized.zone_sha256,
        warnings=normalized.warnings,
        certainty=certainty,
        candidates=candidates,
        windows=tuple(windows),
        transitions_crossed=tuple(traces),
    )


def calculate_calendar_birth_candidates(
    calendar_request: CalendarInput,
    zone: str,
    precision: str,
    jie_edges: tuple[JieBoundary, ...],
    ruleset_id: str,
    *,
    local_time: time | None = None,
    end_local: datetime | None = None,
    start_inclusive: bool = True,
    end_inclusive: bool = False,
    fold: int | None = None,
) -> CalendarChartCandidates:
    """Resolve calendar candidates (including lunar leap=unknown) into four-pillar branches."""
    require(type(calendar_request) is CalendarInput)
    ruleset = _validate_ruleset(ruleset_id)
    calendar_result = convert_calendar(calendar_request)
    if len(calendar_result.candidates) > 1 and precision == 'interval':
        # A single absolute end_local datetime cannot apply across two distinct solar dates.
        require(False)
    branches = tuple(
        CalendarChartBranch(
            calendar_date=cal_date,
            result=calculate_birth_candidates(
                TimeInput(
                    local_date=cal_date.solar,
                    zone=zone,
                    precision=precision,
                    local_time=local_time,
                    end_local=end_local,
                    start_inclusive=start_inclusive,
                    end_inclusive=end_inclusive,
                    fold=fold,
                ),
                jie_edges,
                ruleset,
            ),
        )
        for cal_date in calendar_result.candidates
    )
    return CalendarChartCandidates(calendar_result, branches, ruleset)


def compare_rulesets(instant_utc: datetime, zone: str,
                     jie_edges: tuple[JieBoundary, ...],
                     rulesets: tuple[str, ...] = DEFAULT_RULESETS) -> RulesetComparison:
    """Compare named rulesets on identical UTC instant, zone, and solar-term inputs."""
    require(type(rulesets) is tuple and bool(rulesets) and len(rulesets) <= len(_RULESETS))
    validated = tuple(_validate_ruleset(r) for r in rulesets)
    require(len(set(validated)) == len(validated))
    charts = tuple(calculate_exact_chart(instant_utc, zone, jie_edges, r) for r in validated)
    differing = tuple(
        name for name in _PILLAR_NAMES
        if len({getattr(chart, name) for chart in charts}) > 1
    )
    return RulesetComparison(
        instant_utc=instant_utc,
        zone=zone,
        rulesets=validated,
        charts=charts,
        identical_across_rulesets=not differing,
        differing_pillars=differing,
    )


def diff_charts(before: FourPillars, after: FourPillars) -> ChartDiff:
    """Describe pillar, ruleset, and provenance changes between two FourPillars charts."""
    require(type(before) is FourPillars and type(after) is FourPillars)
    before_prov = (before.source_sha256, before.ephemeris_model_id, before.clock_model_id)
    after_prov = (after.source_sha256, after.ephemeris_model_id, after.clock_model_id)
    return ChartDiff(
        changed_pillars=_changed_pillars(before, after),
        visible_elements_changed=before.visible_elements != after.visible_elements,
        ruleset_changed=before.ruleset_id != after.ruleset_id,
        provenance_changed=before_prov != after_prov,
        before_ruleset_id=before.ruleset_id,
        after_ruleset_id=after.ruleset_id,
        before_provenance=before_prov,
        after_provenance=after_prov,
    )


def jie_edges_from_reviewed(events: tuple) -> tuple[JieBoundary, ...]:
    """Bridge to S1 reviewed terms; refuse unprojectable calendar clock events.

    Call with adjacent annual batches from generate_reviewed_terms(), not
    raw Skyfield SolarTermEvent (which may use invalid historical UTC).
    """
    from .term_clock import ReviewedSolarTerm

    require(type(events) is tuple and 3 <= len(events) <= 200
            and all(type(e) is ReviewedSolarTerm for e in events))
    edges = []
    for event in events:
        require(event.production_authorized is False
                and event.clock.production_authorized is False)
        if event.kasi_id % 2 == 0:
            continue
        require(event.clock.comparable_as_utc
                and event.clock.status in {'modern_utc', 'historical_utc'}
                and utc_datetime(event.clock.instant_utc), 'RELEASE_NOT_APPROVED')
        edges.append(JieBoundary(event.event_year, event.kasi_id,
                                 event.clock.instant_utc,
                                 event.source_sha256,
                                 event.ephemeris_model_id,
                                 event.clock.clock_model_id,
                                 event.clock.status))
    result = tuple(sorted(edges, key=lambda b: b.instant_utc))
    # Validate global month sequence and remove ability to skip a boundary
    # before calculate_exact_chart() selects the right interval.
    require(3 <= len(result) <= 72, 'SOURCE_NOT_AVAILABLE')
    require(all((n.term_id - p.term_id) % 24 == 2 for p, n in zip(result, result[1:])),
            'SOURCE_NOT_AVAILABLE')
    return result
