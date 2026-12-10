"""LA28 performance benchmarks: definitions, scoring and per-athlete reports.

Targets come from "Reverse Engineering LA28 performance benchmarks.xlsx": an
athlete who reaches every benchmark should, in theory, be capable of winning
gold. Every result is shown as **% of benchmark**, where 100% means met:

* higher-is-better metrics (VO2max, W/kg, drafting saving): value / target
* lower-is-better metrics (VO2 at pace, lactate, CdA, %VO2max): target / value

That is the rule the Excel's "Individual Progress" template uses, so the charts
reproduce it. The pure functions here (``score``, ``build_report``) take plain
``Reading`` objects; the DB helpers at the bottom load and save them.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from sqlalchemy import func, select

from app.data.db import get_session
from app.models.tables import Athlete, BenchmarkResult, Workout, WTODashboardAthleteMap

# ---------------------------------------------------------------------------
# Race demand, as derived in the Excel's "demand" sheets
# ---------------------------------------------------------------------------

SWIM_RACE_SPEED = 1500 / (16 * 60 + 20)      # 1500 m in 16:20 = 1.531 m/s (1:05.3 /100 m)
RUN_TEST_SPEED = 1000 / (2 * 60 + 50)        # 2:50 /km = 5.882 m/s (pace of the run benchmarks)


def swim_default_vo2(speed_m_s: float) -> float:
    """VO2 demand (ml/min/kg) at a swim speed with standard economy."""
    return 15.23 + 0.108 * speed_m_s + 15.3 * speed_m_s ** 3


def run_default_vo2(speed_m_s: float) -> float:
    """VO2 demand (ml/min/kg) at a run speed with standard economy."""
    return 11.5 + 7.4 * speed_m_s + 0.108 * speed_m_s ** 3


SWIM_DEFAULT_VO2 = swim_default_vo2(SWIM_RACE_SPEED)   # 70.26
RUN_DEFAULT_VO2 = run_default_vo2(RUN_TEST_SPEED)      # 77.01

# Bike: power at max lactate clearance is 75% of MLSS power; ~12.5 ml O2 per W/kg;
# MLSS taken at 90% of VO2max (coach decision, Dec 2026).
BIKE_WKG_MAX_LA_CLEARANCE = 4.40
BIKE_WKG_MLSS = BIKE_WKG_MAX_LA_CLEARANCE / 0.75       # 5.87
BIKE_VO2_AT_MLSS = BIKE_WKG_MLSS * 12.5                # 73.33
BIKE_VO2MAX = BIKE_VO2_AT_MLSS / 0.90                  # 81.48
BIKE_WATT_PER_CDA = 4.4 * 70 / 0.29                    # 1062 W/m2 (70 kg rider, CdA 0.29 m2)

ECONOMY_TARGET_PCT = 94.0     # "6% better than default economy"

# ---------------------------------------------------------------------------
# Definitions
# ---------------------------------------------------------------------------

SPORTS = [("swim", "Swim"), ("bike", "Bike"), ("run", "Run")]
CHARTS = [
    ("swim", "Swim"),
    ("bike_metabolic", "Bike: metabolic"),
    ("bike_technical", "Bike: technical"),
    ("run", "Run"),
]

ACHIEVED = 1.0
CLOSE = 0.95
_EPS = 1e-6


@dataclass(frozen=True)
class Benchmark:
    key: str
    sport: str            # swim | bike | run
    chart: str            # one of CHARTS
    label: str
    unit: str
    target: float
    direction: str        # "higher" | "lower" is better
    decimals: int
    criterion: str        # the benchmark as written in the source sheet

    @property
    def higher_is_better(self) -> bool:
        return self.direction == "higher"


BENCHMARKS: list[Benchmark] = [
    # Swim
    Benchmark("swim_vo2max", "swim", "swim", "VO2max", "ml/min/kg", 80.0, "higher", 1,
              "VO2max > 80 ml/min/kg"),
    Benchmark("swim_vo2_race_pace", "swim", "swim", "VO2 at 1:05.3 /100 m", "ml/min/kg", 69.0, "lower", 1,
              "VO2tot at 1:05.3 /100 m < 69 ml/min/kg"),
    Benchmark("swim_economy", "swim", "swim", "Swim economy", "% of default", ECONOMY_TARGET_PCT, "lower", 1,
              f"< 94% of default ({SWIM_DEFAULT_VO2:.1f} ml/min/kg at 1:05.3 /100 m)"),
    Benchmark("swim_lactate_rise", "swim", "swim", "Lactate rise, 400 m + 200 m", "mmol/L", 0.4, "lower", 2,
              "400 m + 200 m at 1:05.3 /100 m: delta lactate < 0.4 mmol/L"),
    # Bike: metabolic
    Benchmark("bike_vo2max", "bike", "bike_metabolic", "VO2max", "ml/min/kg", BIKE_VO2MAX, "higher", 1,
              f"VO2max > {BIKE_VO2MAX:.2f} ml/min/kg (MLSS at 90% VO2max)"),
    Benchmark("bike_wkg_max_la_clearance", "bike", "bike_metabolic", "W/kg at max lactate clearance", "W/kg",
              BIKE_WKG_MAX_LA_CLEARANCE, "higher", 2, "> 4.40 W/kg at max lactate clearance rate"),
    Benchmark("bike_wkg_mlss", "bike", "bike_metabolic", "W/kg at MLSS", "W/kg", BIKE_WKG_MLSS, "higher", 2,
              f"> {BIKE_WKG_MLSS:.2f} W/kg at MLSS"),
    Benchmark("bike_vo2_at_mlss", "bike", "bike_metabolic", "VO2 at MLSS", "ml/min/kg", BIKE_VO2_AT_MLSS, "higher", 1,
              f"> {BIKE_VO2_AT_MLSS:.2f} ml/min/kg at MLSS"),
    # Bike: technical
    Benchmark("bike_watt_per_cda", "bike", "bike_technical", "Watts per CdA", "W/m²", BIKE_WATT_PER_CDA, "higher", 0,
              f"> {BIKE_WATT_PER_CDA:.0f} W/m²"),
    Benchmark("bike_cda_per_height", "bike", "bike_technical", "CdA ÷ height", "m²/m", 0.175, "lower", 3,
              "< 0.175 (CdA in m² ÷ height in m)"),
    Benchmark("bike_drafting_saving", "bike", "bike_technical", "Energy saving riding in a group", "%", 40.0, "higher", 0,
              "> 40% energy saving riding in a group"),
    Benchmark("bike_end_lactate", "bike", "bike_technical", "End-of-bike lactate", "mmol/L", 4.0, "lower", 1,
              "< 4.0 mmol/L at the end of the bike"),
    Benchmark("bike_last5_pct_vo2max", "bike", "bike_technical", "Last 5 min of bike", "% VO2max", 80.0, "lower", 0,
              "< 80% VO2max, average of the last 5 min of the bike"),
    # Run
    Benchmark("run_vo2max", "run", "run", "VO2max", "ml/min/kg", 84.0, "higher", 1,
              "VO2max > 84 ml/min/kg"),
    Benchmark("run_vo2_race_pace", "run", "run", "VO2 at 2:50 /km", "ml/min/kg", 70.0, "lower", 1,
              "VO2tot at 2:50 /km ≤ 70 ml/min/kg"),
    Benchmark("run_economy", "run", "run", "Running economy", "% of default", ECONOMY_TARGET_PCT, "lower", 1,
              f"< 94% of default ({RUN_DEFAULT_VO2:.1f} ml/min/kg at 2:50 /km)"),
    Benchmark("run_lactate_rise", "run", "run", "Lactate rise, 2 km + 1 km", "mmol/L", 0.5, "lower", 2,
              "2 km + 1 km at 2:50 /km: delta lactate < 0.5 mmol/L"),
]
BY_KEY: dict[str, Benchmark] = {b.key: b for b in BENCHMARKS}

# Economy is VO2 at race pace as a % of the standard-economy demand at that pace.
# It is calculated from the VO2 result whenever it isn't entered directly.
DERIVED: dict[str, tuple[str, float]] = {
    "swim_economy": ("swim_vo2_race_pace", SWIM_DEFAULT_VO2),
    "run_economy": ("run_vo2_race_pace", RUN_DEFAULT_VO2),
}

# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score(bench: Benchmark, value: float | None) -> float | None:
    """Fraction of benchmark (1.0 = met). None when the value can't be scored."""
    if value is None or not math.isfinite(value):
        return None
    if bench.higher_is_better:
        return value / bench.target
    if value <= 0:
        return None
    return bench.target / value


def status_for(s: float | None) -> str:
    if s is None:
        return "none"
    if s >= ACHIEVED - _EPS:
        return "achieved"
    if s >= CLOSE:
        return "close"
    return "gap"


@dataclass(frozen=True)
class Reading:
    metric_key: str
    test_date: date
    value: float
    source: str | None = None
    derived: bool = False
    note: str | None = None


def with_derived(readings: Iterable[Reading]) -> list[Reading]:
    """Add calculated economy readings on dates that have VO2 but no economy entry."""
    out = list(readings)
    have = {(r.metric_key, r.test_date) for r in out}
    for key, (src_key, default_vo2) in DERIVED.items():
        for r in list(out):
            if r.metric_key == src_key and (key, r.test_date) not in have:
                out.append(Reading(key, r.test_date, r.value / default_vo2 * 100.0, r.source, derived=True))
                have.add((key, r.test_date))
    return out


@dataclass
class Point:
    test_date: date
    value: float
    score: float | None
    derived: bool
    source: str | None


@dataclass
class Row:
    bench: Benchmark
    points: list[Point]
    priority: int | None = None

    @property
    def latest(self) -> Point | None:
        return self.points[-1] if self.points else None

    @property
    def previous(self) -> Point | None:
        return self.points[-2] if len(self.points) > 1 else None

    @property
    def score(self) -> float | None:
        return self.latest.score if self.latest else None

    @property
    def status(self) -> str:
        return status_for(self.score)

    @property
    def best_score(self) -> float | None:
        scores = [p.score for p in self.points if p.score is not None]
        return max(scores) if scores else None

    @property
    def ever_achieved(self) -> bool:
        return status_for(self.best_score) == "achieved"

    @property
    def to_go(self) -> float | None:
        """Change still needed to reach the target, in the metric's units (signed)."""
        if not self.latest or self.status == "achieved":
            return None
        return self.bench.target - self.latest.value

    @property
    def margin(self) -> float | None:
        """How far past the target the latest value is, in units (always >= 0)."""
        if not self.latest or self.status != "achieved":
            return None
        return abs(self.latest.value - self.bench.target)

    @property
    def change(self) -> float | None:
        if not self.latest or not self.previous:
            return None
        return self.latest.value - self.previous.value

    @property
    def improved(self) -> bool | None:
        """True if the last change moved toward/through the target, None if no change."""
        c = self.change
        if c is None or abs(c) < 1e-12:
            return None
        return c > 0 if self.bench.higher_is_better else c < 0


@dataclass
class SportSummary:
    key: str
    label: str
    total: int
    achieved: int
    best_ever: int
    not_tested: int


@dataclass
class Report:
    rows: list[Row]                     # ranked: biggest shortfall first, untested last
    sports: list[SportSummary]
    charts: list[dict]                  # JSON-ready series for the Plotly charts
    tables: list[dict]                  # the same data as plain tables (one per chart)
    test_dates: list[date]
    total: int = 0
    achieved: int = 0
    close: int = 0
    best_ever: int = 0
    not_tested: int = 0
    rows_by_key: dict[str, Row] = field(default_factory=dict)

    @property
    def latest_test(self) -> date | None:
        return self.test_dates[-1] if self.test_dates else None

    @property
    def has_data(self) -> bool:
        return bool(self.test_dates)


def build_report(readings: Iterable[Reading]) -> Report:
    readings = [r for r in with_derived(readings) if r.metric_key in BY_KEY]
    by_metric: dict[str, list[Reading]] = {}
    for r in readings:
        by_metric.setdefault(r.metric_key, []).append(r)

    rows: list[Row] = []
    for b in BENCHMARKS:
        pts = sorted(by_metric.get(b.key, []), key=lambda r: r.test_date)
        rows.append(Row(b, [Point(r.test_date, r.value, score(b, r.value), r.derived, r.source) for r in pts]))
    rows_by_key = {r.bench.key: r for r in rows}

    # Shortfall ranking: every tested benchmark from furthest below to furthest above
    # its target; untested ones last, in definition order.
    tested = sorted((r for r in rows if r.score is not None), key=lambda r: r.score)
    untested = [r for r in rows if r.score is None]
    n = 0
    for r in tested:
        if r.status != "achieved":
            n += 1
            r.priority = n

    sports = []
    for key, label in SPORTS:
        sr = [r for r in rows if r.bench.sport == key]
        sports.append(SportSummary(
            key, label, len(sr),
            sum(r.status == "achieved" for r in sr),
            sum(r.ever_achieved for r in sr),
            sum(r.score is None for r in sr),
        ))

    charts = []
    for slot_chart, title in CHARTS:
        series = []
        for slot, r in enumerate(r for r in rows if r.bench.chart == slot_chart):
            series.append({
                "key": r.bench.key,
                "label": r.bench.label,
                "slot": slot,                    # colour follows the benchmark, not the data
                "x": [p.test_date.isoformat() for p in r.points],
                "y": [round(p.score * 100, 2) if p.score is not None else None for p in r.points],
                "text": [fmt_value(r.bench, p.value) for p in r.points],
            })
        charts.append({
            "key": slot_chart,
            "title": title,
            "series": series,
            "has_data": any(s["x"] for s in series),
            "untested": [s["label"] for s in series if not s["x"]],
        })

    tables = []
    for chart_key, title in CHARTS:
        rs = [r for r in rows if r.bench.chart == chart_key]
        dates = sorted({p.test_date for r in rs for p in r.points})
        tables.append({
            "title": title,
            "dates": dates,
            "rows": [{"bench": r.bench, "cells": [next((p for p in r.points if p.test_date == d), None) for d in dates]}
                     for r in rs],
        })

    return Report(
        rows=tested + untested,
        sports=sports,
        charts=charts,
        tables=tables,
        test_dates=sorted({r.test_date for r in readings}),
        total=len(rows),
        achieved=sum(r.status == "achieved" for r in rows),
        close=sum(r.status == "close" for r in rows),
        best_ever=sum(r.ever_achieved for r in rows),
        not_tested=len(untested),
        rows_by_key=rows_by_key,
    )


def fmt_number(v: float | None, decimals: int, signed: bool = False) -> str:
    if v is None:
        return "–"
    s = f"{abs(v):,.{decimals}f}"
    if signed:
        return ("+" if v > 0 else "−" if v < 0 else "±") + s
    return ("−" + s) if v < 0 else s


def fmt_value(bench: Benchmark, v: float | None) -> str:
    sep = "" if bench.unit.startswith("%") else " "      # "45%", "93.9% of default", "4.20 W/kg"
    return f"{fmt_number(v, bench.decimals)}{sep}{bench.unit}"


def fmt_delta(bench: Benchmark, v: float | None, signed: bool = True) -> str:
    """A difference in the metric's units; differences between percentages are in points."""
    unit = bench.unit
    if unit.startswith("%"):
        unit = "pt" if v is not None and round(abs(v), bench.decimals) == 1 else "pts"
    return f"{fmt_number(v, bench.decimals, signed=signed)} {unit}"


def display_name(name: str | None) -> str:
    """Capitalise words stored all lower-case ('Keller norland' -> 'Keller Norland')."""
    if not name:
        return "Unnamed athlete"
    return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in name.split())


# ---------------------------------------------------------------------------
# Demo athlete: the example data from the Excel template (5 tests)
# ---------------------------------------------------------------------------

DEMO_KEY = "demo"
DEMO_NAME = "Demo athlete (Excel example data)"
_DEMO_DATES = [date(2025, 5, 1), date(2025, 10, 27), date(2026, 1, 3), date(2026, 4, 5), date(2026, 10, 29)]
_DEMO_VALUES: dict[str, list[float]] = {
    "swim_vo2max": [78, 81, 80, 80.5, 83],
    "swim_vo2_race_pace": [72, 74, 70, 68, 66],
    "swim_lactate_rise": [0.55, 0.55, 0.5, 0.35, 0.4],
    "bike_vo2max": [78, 81, 80, 80.5, 83],
    "bike_wkg_max_la_clearance": [4.2, 4.3, 4.5, 4.4, 4.2],
    "bike_end_lactate": [4.5, 4.2, 3.8, 5.0, 4.5],
    "bike_last5_pct_vo2max": [85, 79, 77, 82, 79],
    "bike_cda_per_height": [0.18, 0.17, 0.16, 0.19, 0.17],
    "bike_drafting_saving": [30, 45, 43, 36, 45],
    "run_vo2max": [78, 81, 80, 80.5, 83],
    "run_vo2_race_pace": [72, 74, 70, 68, 66],
    "run_lactate_rise": [0.55, 0.55, 0.5, 0.35, 0.4],
}
DEMO_READINGS: list[Reading] = [
    Reading(key, d, float(v), "Excel example data")
    for key, values in _DEMO_VALUES.items()
    for d, v in zip(_DEMO_DATES, values)
]

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------


def podium_athletes() -> list[dict]:
    """Project Podium athletes (the athlete map the race dashboards use), plus anyone with results.

    Returns ``[{"id", "name", "n_tests"}]`` sorted by name.
    """
    with get_session() as s:
        mapped = s.execute(
            select(Athlete.id, Athlete.name, WTODashboardAthleteMap.wto_athlete_id)
            .join(WTODashboardAthleteMap, WTODashboardAthleteMap.podium_athlete_id == Athlete.id)
        ).all()
        tests = dict(s.execute(
            select(BenchmarkResult.athlete_id, func.count(func.distinct(BenchmarkResult.test_date)))
            .group_by(BenchmarkResult.athlete_id)
        ).all())
        mapped_ids = [int(r[0]) for r in mapped]
        last_workout = dict(s.execute(
            select(Workout.athlete_id, func.max(Workout.date))
            .where(Workout.athlete_id.in_(mapped_ids)).group_by(Workout.athlete_id)
        ).all()) if mapped_ids else {}
        kept = one_per_person(mapped, tests, last_workout)
        extra_ids = set(tests) - {aid for aid, _ in kept}
        extra = s.execute(select(Athlete.id, Athlete.name).where(Athlete.id.in_(extra_ids))).all() if extra_ids else []
    seen: dict[int, dict] = {}
    for aid, name in [*kept, *extra]:
        seen.setdefault(int(aid), {"id": int(aid), "name": display_name(name), "n_tests": int(tests.get(aid, 0))})
    return sorted(seen.values(), key=lambda a: a["name"].lower())


def one_per_person(mapped, tests: dict, last_workout: dict) -> list[tuple[int, str]]:
    """Keep one athlete row per World Triathlon athlete.

    Someone with two TrainingPeaks accounts has two athlete rows mapped to the same
    World Triathlon id. Keep the row with benchmark results, else the one with the most
    recent workout, else the lowest id. ``mapped`` rows are (athlete id, name, WT id).
    """
    best: dict[tuple, tuple] = {}
    for aid, name, wto_id in mapped:
        aid = int(aid)
        person = ("wt", wto_id) if wto_id is not None else ("athlete", aid)
        rank = (tests.get(aid, 0), last_workout.get(aid) or date.min, -aid)
        if person not in best or rank > best[person][0]:
            best[person] = (rank, aid, name)
    return [(aid, name) for _, aid, name in best.values()]


def find_athlete(name: str) -> tuple[int, str]:
    """Resolve an athlete by id ("46" or "#46") or by name, ignoring case.

    Names are looked up in the Project Podium list first, then among all athletes.
    A name that matches more than one athlete is an error, never a guess.
    """
    text = " ".join((name or "").split())
    if text.lstrip("#").isdigit():
        athlete_id = int(text.lstrip("#"))
        with get_session() as s:
            a = s.get(Athlete, athlete_id)
        if a is None:
            raise LookupError(f"No athlete with id {athlete_id}.")
        return athlete_id, display_name(a.name)
    want = text.lower()
    hits = [(a["id"], a["name"]) for a in podium_athletes() if a["name"].lower() == want]
    if not hits:
        with get_session() as s:
            hits = [(int(i), display_name(n)) for i, n in
                    s.execute(select(Athlete.id, Athlete.name).where(func.lower(Athlete.name) == want)).all()]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        ids = ", ".join(f"#{i}" for i, _ in sorted(hits))
        raise LookupError(f"More than one athlete is named {name!r} ({ids}); put the id in the athlete column instead.")
    raise LookupError(f"No athlete named {name!r}.")


def athlete_name(athlete_id: int) -> str:
    with get_session() as s:
        a = s.get(Athlete, int(athlete_id))
        return display_name(a.name if a else None)


def load_readings(athlete_id: int) -> list[Reading]:
    with get_session() as s:
        rows = s.execute(
            select(BenchmarkResult).where(BenchmarkResult.athlete_id == int(athlete_id))
            .order_by(BenchmarkResult.test_date)
        ).scalars().all()
        return [Reading(r.metric_key, r.test_date, float(r.value), r.source) for r in rows]


def upsert_readings(athlete_id: int, readings: Iterable[Reading], entered_by: str | None = None) -> dict:
    """Insert or update results for one athlete. Returns counts of inserted/updated/unchanged."""
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    with get_session() as s:
        for r in readings:
            if r.metric_key not in BY_KEY:
                raise ValueError(f"Unknown benchmark metric: {r.metric_key}")
            row = s.execute(select(BenchmarkResult).where(
                BenchmarkResult.athlete_id == int(athlete_id),
                BenchmarkResult.metric_key == r.metric_key,
                BenchmarkResult.test_date == r.test_date,
            )).scalars().first()
            if row is None:
                s.add(BenchmarkResult(athlete_id=int(athlete_id), metric_key=r.metric_key, test_date=r.test_date,
                                      value=float(r.value), source=r.source, note=r.note, entered_by=entered_by))
                counts["inserted"] += 1
            elif (abs(row.value - float(r.value)) > 1e-9 or (r.source and row.source != r.source)
                  or (r.note and row.note != r.note)):
                row.value = float(r.value)
                row.source = r.source or row.source
                row.note = r.note or row.note
                row.entered_by = entered_by or row.entered_by
                counts["updated"] += 1
            else:
                counts["unchanged"] += 1
        s.commit()
    return counts
