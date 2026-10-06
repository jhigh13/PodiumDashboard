"""Olympic Standard page: auth + rendering against stubbed os_* rows (no DB)."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.services.olympic_standard as svc
from app.webapp.app import app, require_coach

TEST = {"athlete": "Braxton Legg", "test_date": date(2026, 4, 18), "vo2max_ml_kg_min": 84.2, "vlamax": 0.56,
        "at_w_kg": 5.56, "at_pct_vo2max": 82.6, "fatmax_w": 278, "carbmax_w_kg": 3.69, "glycogen_g_kg": 7.5,
        "body_mass_kg": 74.8, "body_fat_pct": 11.4}
TEST_OLD = dict(TEST, test_date=date(2025, 9, 5), vo2max_ml_kg_min=78.9, at_w_kg=4.70, vlamax=0.82)
LEVERS = [
    {"athlete": "Braxton Legg", "standard": "olympic", "lever": "Swim", "metric": "swim gap", "races": 13,
     "current": 25.0, "target": None, "delta_s": 5.3, "per_unit": 0.35, "unit": "s/100 m"},
    {"athlete": "Braxton Legg", "standard": "olympic", "lever": "Position", "metric": "front pack", "races": 13,
     "current": 0.62, "target": 0.83, "delta_s": None, "per_unit": None, "unit": "rate"},
    {"athlete": "Braxton Legg", "standard": "olympic", "lever": "Run", "metric": "run gap", "races": 13,
     "current": 72.0, "target": None, "delta_s": 64.0, "per_unit": 9.05, "unit": "s/km"},
]
REVIEW = {"athlete": "Braxton Legg", "race": "Pontevedra 2026", "sheet": "ELITE MEN", "event_id": 195088, "rank": 18.0,
          "status": "FIN", "gap_to_bronze": 128.0, "swim_exit_pos": 30.0, "swim_gap": 26.0, "made_selection": False,
          "selection_gap": 9.0, "t2_entry_gap_front": 46.0, "run": 1852.0, "run_rank": 18.0,
          "positional_vs_gold": 53.0, "run_vs_gold": 79.0, "what_if_place": 9.0, "primary_limiter": "Run",
          "position_loss": "Swim"}
RACE = {"event_date": date(2026, 9, 23), "event_name": "2026 World Triathlon Championship Finals Pontevedra",
        "prog_name": "Elite Men", "level": "Olympic/WTCS", "distance_kind": "standard", "finish_pos": 18.0,
        "field": 60.0, "swim_gap": 26.0, "front_at_t2": False, "t2_gap": 46.0, "run_gap_fastest": 67.0,
        "olympic_swim_gap_to_std": 5.2, "olympic_run_gap_to_std": 48.5, "u23_swim_gap_to_std": 13.5,
        "u23_run_gap_to_std": 41.0}
SIM = {"file": "pontevedra/braxtonl_ponte_bikesim.xlsx", "event_name": RACE["event_name"], "event_date": RACE["event_date"],
       "prog_name": "Elite Men", "duration_min": 51.3, "avg_w": 293.5, "np_w": 326.5, "np_pct_at": 78.5,
       "min_above_at": 4.2, "surges_600w": 79, "lab_peak": 2.8, "qa_flags": "", "test_at_w": 416.0,
       "test_date": date(2026, 4, 18)}


def _fake_rows(sql: str, **params):
    if "os_meta" in sql:
        return [{"ok": 1, "built_at": "2026-10-05", "standard_since": "2022-07-01"}]
    if "FROM os_athlete" in sql:
        return [{"athlete": "Braxton Legg"}]
    if "os_medal_standard" in sql:
        return [{"level": "olympic", "tier": "series", "distance_kind": "standard", "metric": "swim_gap",
                 "races": 22, "medallists": 66, "p25": 6.0, "p50": 13.0, "p75": 20.8}]
    if "os_phys_test" in sql:
        return [TEST_OLD, TEST]
    if "os_lever" in sql:
        return [l for l in LEVERS if l["standard"] == params.get("s", "olympic")]
    if "os_review" in sql:
        return [REVIEW]
    if "FROM os_race WHERE" in sql:
        return [RACE]
    if "os_race_sim_series" in sql:
        return [{"t_s": 0, "power_w": 300.0, "lab": 1.2, "vo2_pct": 70.0}, {"t_s": 5, "power_w": 450.0, "lab": 1.4, "vo2_pct": 75.0}]
    if "os_race_sim" in sql:
        return [SIM]
    return []


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(svc, "_rows", _fake_rows)
    app.dependency_overrides[require_coach] = lambda: 1
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_requires_login():
    assert TestClient(app).get("/standard").status_code == 401


def test_board_renders(client):
    r = client.get("/standard")
    assert r.status_code == 200
    assert "Braxton Legg" in r.text and "84.2" in r.text and "+64 s" in r.text and "2:08" in r.text


def test_u23_toggle_has_no_lever_rows(client):
    r = client.get("/standard?std=u23")
    assert r.status_code == 200 and "U23 waypoint" in r.text


def test_athlete_partial(client):
    r = client.get("/partials/standard/athlete", params={"athlete": "Braxton Legg"})
    assert r.status_code == 200
    assert "Front-group what-if" in r.text and "+5.3" in r.text      # VO2max change 78.9 -> 84.2
    assert "braxtonl_ponte_bikesim" in r.text


def test_sim_partial(client):
    r = client.get("/partials/standard/sim", params={"file": SIM["file"]})
    assert r.status_code == 200 and "AT 416 W" in r.text


def test_phys_trend_and_rank(monkeypatch):
    monkeypatch.setattr(svc, "_rows", _fake_rows)
    vo2 = next(m for m in svc.phys_trend("Braxton Legg") if m["col"] == "vo2max_ml_kg_min")
    assert vo2["first"] == 78.9 and vo2["latest"] == 84.2
    assert svc.cohort_rank("vo2max_ml_kg_min", "Braxton Legg") == (1, 1)
