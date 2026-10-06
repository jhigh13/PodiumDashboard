"""Read-side for the Olympic Standard page.

All numbers are precomputed in triathlon-db (``scripts/build_olympic_standard.py``)
and published to the triathlon-db Supabase replica as ``os_*`` tables. This module
only runs small SELECTs against them (via ``get_triathlon_engine``) and shapes rows
for the templates; there is no heavy computation in the request path.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import text

from app.data.triathlon_db import get_triathlon_engine

_TTL_S = 600
_cache: dict[str, tuple[float, Any]] = {}
_engine = None   # get_triathlon_engine() builds a new engine per call; reuse one pool here.

STANDARDS = {"olympic": "Olympic standard", "u23": "U23 waypoint"}
LEVEL_ORDER = ["Olympic/WTCS", "U23 Worlds", "World Cup", "Continental Champs", "Continental Cup", "Other"]
PHYS_METRICS = [
    # column, label, unit, decimals
    ("vo2max_ml_kg_min", "VO2max", "ml/kg/min", 1),
    ("vlamax", "VLamax", "mmol/L/s", 2),
    ("at_w_kg", "AT (MLSS)", "W/kg", 2),
    ("at_pct_vo2max", "AT", "% VO2max", 1),
    ("fatmax_w", "FatMax", "W", 0),
    ("carbmax_w_kg", "CarbMax", "W/kg", 2),
    ("glycogen_g_kg", "Glycogen", "g/kg", 2),
    ("body_mass_kg", "Body mass", "kg", 1),
    ("body_fat_pct", "Body fat", "%", 1),
]


def _rows(sql: str, **params) -> list[dict]:
    key = sql + repr(sorted(params.items()))
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _TTL_S:
        return hit[1]
    global _engine
    if _engine is None:
        _engine = get_triathlon_engine()
    if _engine is None:
        return []
    with _engine.connect() as conn:
        rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    _cache[key] = (time.time(), rows)
    return rows


def _num(v) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def available() -> bool:
    try:
        return bool(_rows("SELECT 1 AS ok FROM os_meta LIMIT 1"))
    except Exception:
        return False


def meta() -> dict:
    r = _rows("SELECT * FROM os_meta LIMIT 1")
    return r[0] if r else {}


def athletes() -> list[str]:
    return [r["athlete"] for r in _rows("SELECT athlete FROM os_athlete ORDER BY athlete")]


def medal_standard(gender: str = "male") -> list[dict]:
    return _rows("""
        SELECT level, tier, distance_kind, metric, races, medallists, p25, p50, p75
        FROM os_medal_standard WHERE gender = :g
        ORDER BY level DESC, tier DESC, distance_kind, metric
    """, g=gender)


def standard_value(gender: str, level: str, tier: str, distance_kind: str, metric: str, q: str = "p50") -> float | None:
    for r in medal_standard(gender):
        if (r["level"], r["tier"], r["distance_kind"], r["metric"]) == (level, tier, distance_kind, metric):
            return _num(r[q])
    return None


def phys_tests(athlete: str | None = None) -> list[dict]:
    if athlete:
        return _rows("SELECT * FROM os_phys_test WHERE athlete = :a ORDER BY test_date", a=athlete)
    return _rows("SELECT * FROM os_phys_test ORDER BY athlete, test_date")


def latest_tests() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in phys_tests():
        out[r["athlete"]] = r          # rows are date-ordered, last wins
    return out


def levers(athlete: str | None = None, std: str = "olympic") -> list[dict]:
    if athlete:
        return _rows("SELECT * FROM os_lever WHERE athlete = :a AND standard = :s", a=athlete, s=std)
    return _rows("SELECT * FROM os_lever WHERE standard = :s ORDER BY athlete", s=std)


def races(athlete: str) -> list[dict]:
    rows = _rows("SELECT * FROM os_race WHERE athlete = :a ORDER BY event_date DESC", a=athlete)
    return rows


def reviews(athlete: str | None = None) -> list[dict]:
    if athlete:
        return _rows("SELECT * FROM os_review WHERE athlete = :a ORDER BY event_id DESC", a=athlete)
    return _rows("SELECT * FROM os_review ORDER BY event_id DESC, rank")


def sims(athlete: str) -> list[dict]:
    return _rows("SELECT * FROM os_race_sim WHERE athlete = :a ORDER BY event_date DESC", a=athlete)


def sim_series(file: str) -> list[dict]:
    return _rows("SELECT t_s, power_w, lab, vo2_pct FROM os_race_sim_series WHERE file = :f ORDER BY t_s", f=file)


@dataclass
class BoardRow:
    athlete: str
    test: dict | None
    levers: dict[str, dict] = field(default_factory=dict)
    review: dict | None = None
    races_12m: int = 0


def board(std: str = "olympic") -> list[BoardRow]:
    tests = latest_tests()
    lev: dict[str, dict[str, dict]] = {}
    for r in levers(std=std):
        lev.setdefault(r["athlete"], {})[r["lever"]] = r
    rev: dict[str, dict] = {}
    for r in reviews():
        rev.setdefault(r["athlete"], r)       # most recent event first
    rows = []
    for a in athletes():
        lv = lev.get(a, {})
        n = max((int(v.get("races") or 0) for v in lv.values()), default=0)
        rows.append(BoardRow(athlete=a, test=tests.get(a), levers=lv, review=rev.get(a), races_12m=n))
    return rows


def phys_trend(athlete: str) -> list[dict]:
    """Per metric: first, latest and change, for the athlete's tests."""
    tests = phys_tests(athlete)
    if not tests:
        return []
    first, last = tests[0], tests[-1]
    out = []
    for col, label, unit, dec in PHYS_METRICS:
        a, b = _num(first.get(col)), _num(last.get(col))
        out.append({"col": col, "label": label, "unit": unit, "dec": dec, "first": a, "latest": b,
                    "change": (b - a) if a is not None and b is not None else None,
                    "series": [(str(t["test_date"]), _num(t.get(col))) for t in tests]})
    return out


def cohort_rank(metric: str, athlete: str) -> tuple[int, int] | None:
    """Rank of the athlete's latest value within the cohort's latest tests (1 = highest)."""
    vals = {a: _num(t.get(metric)) for a, t in latest_tests().items()}
    vals = {a: v for a, v in vals.items() if v is not None}
    if athlete not in vals:
        return None
    ordered = sorted(vals.values(), reverse=True)
    return ordered.index(vals[athlete]) + 1, len(ordered)


def race_rows(athlete: str, std: str = "olympic") -> list[dict]:
    """Races shaped for the history table/chart with gaps to the chosen standard."""
    out = []
    for r in races(athlete):
        out.append({
            "date": r["event_date"], "event": r["event_name"], "prog": r["prog_name"], "level": r["level"],
            "distance": r["distance_kind"], "place": _num(r["finish_pos"]), "field": _num(r["field"]),
            "swim_gap": _num(r["swim_gap"]), "front_at_t2": bool(r["front_at_t2"]),
            "t2_gap": _num(r["t2_gap"]), "run_gap": _num(r["run_gap_fastest"]),
            "swim_to_std": _num(r.get(f"{std}_swim_gap_to_std")),
            "run_to_std": _num(r.get(f"{std}_run_gap_to_std")),
        })
    return out


def fmt_date(d) -> str:
    if isinstance(d, str) and len(d) >= 10:
        try:
            d = date.fromisoformat(d[:10])
        except ValueError:
            return d
    if isinstance(d, date):
        return d.strftime("%d %b %Y")
    return str(d or "")
