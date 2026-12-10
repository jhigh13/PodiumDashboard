"""LA28 Olympic Qualification ranking helpers (World Triathlon categories 11 / 12).

The Olympic Qualification ranking differs from the World Rankings: results keep
full value for the whole window (18 May 2026 to 18 May 2028), an athlete's best
7 results per 12-month part count (12 max in total), and at most 8 counting
results may be shorter than Olympic distance. So instead of points-at-risk, the
useful views are the counting-race mix (distance and race type) and a projection
of where everyone would sit with a full set of counting results.

Race-type and distance rules mirror ``scripts/weekly_rankings_email.py`` in the
triathlon-db repo so the weekly email and this dashboard agree.
"""
from __future__ import annotations

from collections import Counter
from datetime import date

from sqlalchemy import text

OLYMPIC_CATEGORIES = {11, 12}
# Program whose leg distances define each result's distance.
OLYMPIC_PROG_NAME = {11: "Elite Men", 12: "Elite Women"}
# Counting results allowed per 12-month part of the window. The projection
# fills to this cap, i.e. it models the first part (to 18 May 2027).
MAX_PER_PART = 7
PART1_END = date(2027, 5, 18)
# Max counting results shorter than Olympic distance across the whole window.
SPRINT_CAP = 8
# Flag athletes with at least this many counting results but none at Olympic distance.
NO_OLY_FLAG_MIN = 4
# One result is too little to project from (a single World Cup win would
# project as seven wins), so those athletes keep their current points.
MIN_RESULTS_TO_PROJECT = 2
TOP_N = 30
DEFAULT_HIGHLIGHT_COUNTRY = "United States"

_CONTINENTS = ("americas", "europe", "africa", "asia", "oceania")


def classify_race(event_title: str | None) -> str:
    """Bucket a ranking-breakdown event into WTCS / WC / CONT / OTHER by title."""
    t = (event_title or "").lower()
    # Series, the Finals and the LA28 Test Event all carry WTCS-level points.
    if any(k in t for k in ("championship series", "championship finals",
                            "grand final", "test event")):
        return "WTCS"
    if "world triathlon cup" in t:
        return "WC"
    if " games" in t or ("championships" in t and any(c in t for c in _CONTINENTS)):
        return "CONT"
    return "OTHER"


def classify_distance(run_m, bike_m, category: str | None) -> str | None:
    """'OLY' for Olympic distance, 'SPRINT' for anything shorter, None if unknown.

    Stored leg distances win over the API's category tag, which is sometimes
    wrong (Pontevedra 2026 elite raced 1.5/40/10 but is tagged 'sprint').
    """
    if run_m or bike_m:
        return "OLY" if (run_m or 0) >= 8000 or (bike_m or 0) >= 30000 else "SPRINT"
    cat = (category or "").lower()
    if cat == "standard":
        return "OLY"
    if "sprint" in cat:
        return "SPRINT"
    return None


def _event_distances(conn, cat_id: int, event_ids: list[int]) -> dict[int, str | None]:
    if not event_ids:
        return {}
    rows = conn.execute(text("""
        SELECT event_id, run_distance, bike_distance, prog_distance_category
        FROM events
        WHERE event_id = ANY(:ids) AND prog_name = :prog
    """), {"ids": event_ids, "prog": OLYMPIC_PROG_NAME[cat_id]}).mappings().all()
    out: dict[int, str | None] = {}
    for r in rows:
        eid = int(r["event_id"])
        out[eid] = out.get(eid) or classify_distance(
            r["run_distance"], r["bike_distance"], r["prog_distance_category"])
    return out


def load_breakdown(conn, cat_id: int, athlete_ids: list[int] | None = None) -> list[dict]:
    """Latest breakdown snapshot per athlete, each row tagged with distance + race type."""
    params: dict = {"cat_id": cat_id}
    athlete_filter = ""
    if athlete_ids is not None:
        if not athlete_ids:
            return []
        athlete_filter = "AND athlete_id = ANY(:ids)"
        params["ids"] = athlete_ids
    rows = conn.execute(text(f"""
        WITH latest_per_athlete AS (
            SELECT athlete_id, MAX(retrieved_at) AS latest
            FROM athlete_ranking_breakdown
            WHERE ranking_cat_id = :cat_id {athlete_filter}
            GROUP BY athlete_id
        )
        SELECT abd.athlete_id, abd.event_id, abd.event_title, abd.event_finish_date,
               abd.points, abd.position, abd.included
        FROM athlete_ranking_breakdown abd
        JOIN latest_per_athlete lpa
          ON abd.athlete_id = lpa.athlete_id AND abd.retrieved_at = lpa.latest
        WHERE abd.ranking_cat_id = :cat_id
    """), params).mappings().all()

    seen: set[tuple[int, int]] = set()
    out: list[dict] = []
    for r in rows:
        key = (int(r["athlete_id"]), int(r["event_id"]))
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(r))
    dist = _event_distances(conn, cat_id, sorted({e for _, e in seen}))
    for r in out:
        r["distance"] = dist.get(int(r["event_id"]))
        r["race_type"] = classify_race(r["event_title"])
    return out


def _empty_mix() -> dict:
    return {"counting": 0, "OLY": 0, "SPRINT": 0, "WTCS": 0, "WC": 0, "CONT": 0,
            "pts_sum": 0.0, "unknown_dist": 0}


def summarise_mix(breakdown: list[dict]) -> dict[int, dict]:
    """Per-athlete counting-results mix from tagged breakdown rows."""
    mix: dict[int, dict] = {}
    for r in breakdown:
        if r.get("included") is False:
            continue
        m = mix.setdefault(int(r["athlete_id"]), _empty_mix())
        m["counting"] += 1
        m["pts_sum"] += float(r.get("points") or 0.0)
        if r["race_type"] in m:
            m[r["race_type"]] += 1
        if r["distance"]:
            m[r["distance"]] += 1
        else:
            m["unknown_dist"] += 1
    for m in mix.values():
        m["avg_pts"] = m["pts_sum"] / m["counting"] if m["counting"] else None
        m["no_oly_flag"] = m["counting"] >= NO_OLY_FLAG_MIN and m["OLY"] == 0
        m["sprint_only"] = m["counting"] > 0 and m["OLY"] == 0 and m["unknown_dist"] == 0
    return mix


def load_leaderboard(conn, cat_id: int) -> list[dict]:
    """Every athlete in the latest snapshot, with race mix, weekly change and projection.

    Sorted by current rank. Projection: each athlete's open slots (up to
    MAX_PER_PART) are filled at their current average points per counting
    result, so with a full set the projected score is MAX_PER_PART x average.
    """
    rows = [dict(r) for r in conn.execute(text("""
        WITH cd AS (
            SELECT MAX(retrieved_at) AS latest FROM athlete_rankings
            WHERE ranking_cat_id = :cat_id
        )
        SELECT ar.athlete_id, ar.athlete_name, ar.rank_position, ar.total_points,
               ar.retrieved_at, a.country
        FROM athlete_rankings ar
        JOIN cd ON ar.retrieved_at = cd.latest
        LEFT JOIN athlete a ON ar.athlete_id = a.athlete_id
        WHERE ar.ranking_cat_id = :cat_id
        ORDER BY ar.rank_position
    """), {"cat_id": cat_id}).mappings().all()]
    if not rows:
        return []

    # Weekly change: most recent snapshot at least 6 days before the latest.
    prev_ranks: dict[int, int] = {}
    prev_week = conn.execute(text("""
        SELECT DISTINCT retrieved_at FROM athlete_rankings
        WHERE ranking_cat_id = :cat_id
          AND retrieved_at <= (SELECT MAX(retrieved_at) FROM athlete_rankings
                               WHERE ranking_cat_id = :cat_id) - INTERVAL '6 days'
        ORDER BY retrieved_at DESC LIMIT 1
    """), {"cat_id": cat_id}).scalar()
    if prev_week:
        prev_ranks = {r[0]: r[1] for r in conn.execute(text("""
            SELECT athlete_id, rank_position FROM athlete_rankings
            WHERE ranking_cat_id = :cat_id AND retrieved_at = :d
        """), {"cat_id": cat_id, "d": prev_week}).fetchall()}

    mix = summarise_mix(load_breakdown(conn, cat_id))
    for r in rows:
        aid = r["athlete_id"]
        m = mix.get(aid, _empty_mix() | {"avg_pts": None, "no_oly_flag": False, "sprint_only": False})
        r["mix"] = m
        old = prev_ranks.get(aid)
        r["change"] = (old - r["rank_position"]) if old is not None else None
        pts = float(r["total_points"] or 0.0)
        r["points"] = pts
        r["open_slots"] = max(0, MAX_PER_PART - m["counting"])
        r["projectable"] = m["counting"] >= MIN_RESULTS_TO_PROJECT
        r["proj_points"] = pts + (r["open_slots"] * m["avg_pts"]
                                  if r["projectable"] and m["avg_pts"] else 0.0)

    ordered = sorted(rows, key=lambda r: -r["proj_points"])
    for i, r in enumerate(ordered):
        # Ties share the better rank.
        if i and abs(r["proj_points"] - ordered[i - 1]["proj_points"]) < 1e-6:
            r["proj_rank"] = ordered[i - 1]["proj_rank"]
        else:
            r["proj_rank"] = i + 1
        r["proj_move"] = r["rank_position"] - r["proj_rank"]  # positive = moves up
    return rows


def build_projection(leaderboard: list[dict], highlight_country: str = "",
                     top_n: int = TOP_N, show_extra: int = 10) -> dict:
    """Projected top-N view: table rows, country comparison, cut-line stats."""
    country = highlight_country or DEFAULT_HIGHLIGHT_COUNTRY
    by_proj = sorted(leaderboard, key=lambda r: (r["proj_rank"], r["rank_position"]))
    by_now = sorted(leaderboard, key=lambda r: r["rank_position"])

    now_counts = Counter(r["country"] for r in by_now if r["rank_position"] <= top_n)
    proj_counts = Counter(r["country"] for r in by_proj if r["proj_rank"] <= top_n)
    nations = sorted(set(now_counts) | set(proj_counts),
                     key=lambda c: (-proj_counts.get(c, 0), -now_counts.get(c, 0), c or ""))
    country_rows = [{"country": c or "Unknown", "now": now_counts.get(c, 0),
                     "proj": proj_counts.get(c, 0),
                     "delta": proj_counts.get(c, 0) - now_counts.get(c, 0),
                     "highlight": c == country} for c in nations]

    nth_now = by_now[top_n - 1]["points"] if len(by_now) >= top_n else None
    nth_proj = by_proj[top_n - 1]["proj_points"] if len(by_proj) >= top_n else None
    shown = [r for r in by_proj if r["proj_rank"] <= top_n + show_extra]
    shown_ids = {r["athlete_id"] for r in shown}
    country_beyond = [r for r in by_proj
                      if r["country"] == country and r["athlete_id"] not in shown_ids]
    country_athletes = [r for r in by_now if r["country"] == country]

    return {
        "rows": shown,
        "country_beyond": country_beyond,
        "country_rows": country_rows,
        "highlight_country": country,
        "top_n": top_n,
        "nth_now": nth_now,
        "nth_proj": nth_proj,
        "per_race_bar": (nth_proj / MAX_PER_PART) if nth_proj else None,
        "country_now": now_counts.get(country, 0),
        "country_proj": proj_counts.get(country, 0),
        "country_in_out": {
            "drop_out": [r for r in country_athletes
                         if r["rank_position"] <= top_n < r["proj_rank"]],
            "move_in": [r for r in country_athletes
                        if r["proj_rank"] <= top_n < r["rank_position"]],
        },
        "max_per_part": MAX_PER_PART,
        "min_results": MIN_RESULTS_TO_PROJECT,
        "part1_end": PART1_END,
        "past_part1": date.today() > PART1_END,
    }
