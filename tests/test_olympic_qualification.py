"""Pure-logic tests for the LA28 Olympic Qualification helpers (no DB)."""
from app.services.olympic_qualification import (
    MAX_PER_PART,
    build_projection,
    classify_distance,
    classify_race,
    summarise_mix,
)


def test_classify_distance_prefers_leg_distances_over_tag():
    # Pontevedra 2026 elite: tagged 'sprint' by the API but raced 1.5 / 40 / 10.
    assert classify_distance(10000, 40000, "sprint") == "OLY"
    assert classify_distance(5000, 20000, "standard") == "SPRINT"
    assert classify_distance(None, None, "standard") == "OLY"
    assert classify_distance(None, None, "super_sprint") == "SPRINT"
    assert classify_distance(None, None, None) is None


def test_classify_race():
    assert classify_race("2026 World Triathlon Championship Finals Pontevedra") == "WTCS"
    assert classify_race("2026 World Triathlon Championship Series Hamburg") == "WTCS"
    assert classify_race("2026 World Triathlon Cup Huatulco") == "WC"
    assert classify_race("2026 Americas Triathlon Championships Antofagasta") == "CONT"
    assert classify_race("2026 Aichi-Nagoya Asian Games") == "CONT"


def _ev(aid, eid, pts, dist="SPRINT", kind="WC", included=True):
    return {"athlete_id": aid, "event_id": eid, "points": pts, "distance": dist,
            "race_type": kind, "included": included}


def test_summarise_mix_counts_only_included_and_flags_no_olympic():
    rows = [_ev(1, e, 300) for e in range(5)] + [_ev(1, 99, 10, included=False)]
    rows += [_ev(2, 1, 400, "OLY", "WTCS"), _ev(2, 2, 200)]
    mix = summarise_mix(rows)
    assert mix[1]["counting"] == 5 and mix[1]["avg_pts"] == 300
    assert mix[1]["no_oly_flag"] and mix[1]["sprint_only"]
    assert mix[2]["OLY"] == 1 and mix[2]["WTCS"] == 1 and not mix[2]["no_oly_flag"]


def _athlete(aid, rank, country, counting, avg):
    pts = counting * avg
    proj = pts + (MAX_PER_PART - counting) * avg if counting >= 2 else pts
    return {"athlete_id": aid, "athlete_name": f"A{aid}", "country": country,
            "rank_position": rank, "points": pts, "proj_points": proj,
            "mix": {"counting": counting, "avg_pts": avg, "no_oly_flag": False, "sprint_only": False}}


def test_projection_ranks_by_points_per_race_at_full_load():
    # A has volume (7 x 300), B has pace (3 x 400): B passes A at max results.
    board = [_athlete(1, 1, "USA", 7, 300), _athlete(2, 2, "FRA", 3, 400),
             _athlete(3, 3, "USA", 1, 900)]  # one result: not projected
    ordered = sorted(board, key=lambda r: -r["proj_points"])
    for i, r in enumerate(ordered):
        r["proj_rank"] = i + 1
        r["proj_move"] = r["rank_position"] - r["proj_rank"]
    p = build_projection(board, highlight_country="USA", top_n=1, show_extra=5)
    assert [r["athlete_id"] for r in p["rows"]] == [2, 1, 3]
    assert p["country_now"] == 1 and p["country_proj"] == 0
    assert [r["athlete_id"] for r in p["country_in_out"]["drop_out"]] == [1]
    assert p["per_race_bar"] == 400
