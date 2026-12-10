"""LA28 benchmark dashboard: scoring (checked against the Excel), auth and pages (no DB writes)."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

import app.services.benchmarks as svc
import app.services.portal_auth as auth
from app.webapp.app import app
from app.webapp.routes_benchmarks import optional_portal_user

COACH = auth.PortalIdentity(1, "coach@example.org", "Test Coach", "coach", None)
ATHLETE_USER = auth.PortalIdentity(2, "athlete@example.org", "Test Athlete", "athlete", 7)
READINGS_7 = [
    svc.Reading("swim_vo2max", date(2026, 3, 1), 76.0, "test"),
    svc.Reading("swim_vo2max", date(2026, 9, 1), 78.4, "test"),
    svc.Reading("run_lactate_rise", date(2026, 9, 1), 0.7, "test"),
]


# ---- Definitions & scoring -------------------------------------------------

def test_targets_follow_the_excel_derivations():
    assert svc.BIKE_WKG_MLSS == pytest.approx(5.8667, abs=1e-4)
    assert svc.BIKE_VO2_AT_MLSS == pytest.approx(73.333, abs=1e-3)
    assert svc.BIKE_VO2MAX == pytest.approx(81.481, abs=1e-3)          # MLSS at 90% VO2max
    assert svc.BIKE_WATT_PER_CDA == pytest.approx(1062.07, abs=0.01)
    assert svc.SWIM_DEFAULT_VO2 == pytest.approx(70.2592, abs=1e-4)    # Excel 'Swim demand'!B8
    assert svc.run_default_vo2(10000 / 1710) == pytest.approx(76.3739, abs=1e-4)  # Excel 'Run demand'!B9
    assert svc.BY_KEY["bike_cda_per_height"].target == 0.175
    counts = {k: sum(b.sport == k for b in svc.BENCHMARKS) for k, _ in svc.SPORTS}
    assert counts == {"swim": 4, "bike": 9, "run": 4}
    assert {b.chart for b in svc.BENCHMARKS} == {k for k, _ in svc.CHARTS}


def test_score_matches_excel_template():
    assert svc.score(svc.BY_KEY["swim_vo2max"], 78) == pytest.approx(0.975)            # E8
    assert svc.score(svc.BY_KEY["swim_lactate_rise"], 0.55) == pytest.approx(0.72727, abs=1e-5)  # E12
    assert svc.score(svc.BY_KEY["bike_drafting_saving"], 30) == pytest.approx(0.75)    # E28
    assert svc.score(svc.BY_KEY["bike_end_lactate"], 5.0) == pytest.approx(0.8)        # H22
    assert svc.score(svc.BY_KEY["run_lactate_rise"], 0.35) == pytest.approx(1.42857, abs=1e-5)  # H38
    assert svc.score(svc.BY_KEY["swim_lactate_rise"], 0) is None


def test_status_thresholds():
    assert svc.status_for(1.0) == "achieved"
    assert svc.status_for(0.95) == "close"
    assert svc.status_for(0.9499) == "gap"
    assert svc.status_for(None) == "none"


def test_economy_is_calculated_from_vo2_unless_entered():
    d = date(2026, 1, 1)
    rep = svc.build_report([svc.Reading("swim_vo2_race_pace", d, 66.0)])
    econ = rep.rows_by_key["swim_economy"].latest
    assert econ.derived and econ.value == pytest.approx(93.937, abs=1e-3)
    assert rep.rows_by_key["swim_economy"].status == "achieved"     # 66 ml/min/kg is just under 94% of 70.26

    rep = svc.build_report([svc.Reading("swim_vo2_race_pace", d, 66.0), svc.Reading("swim_economy", d, 96.0)])
    econ = rep.rows_by_key["swim_economy"].latest
    assert not econ.derived and econ.value == 96.0


def test_demo_summary_at_latest_test():
    rep = svc.build_report(svc.DEMO_READINGS)
    assert rep.latest_test == date(2026, 10, 29) and len(rep.test_dates) == 5
    assert (rep.achieved, rep.total, rep.close, rep.not_tested, rep.best_ever) == (11, 17, 2, 3, 13)
    sports = {s.key: (s.achieved, s.total, s.best_ever, s.not_tested) for s in rep.sports}
    assert sports == {"swim": (4, 4, 4, 0), "bike": (4, 9, 6, 3), "run": (3, 4, 3, 0)}


def test_ranking_is_by_shortfall_then_untested():
    rep = svc.build_report(svc.DEMO_READINGS)
    keys = [r.bench.key for r in rep.rows]
    assert keys[:3] == ["bike_end_lactate", "bike_wkg_max_la_clearance", "run_vo2max"]
    assert [r.priority for r in rep.rows[:4]] == [1, 2, 3, None]
    assert keys[-3:] == ["bike_wkg_mlss", "bike_vo2_at_mlss", "bike_watt_per_cda"]
    scores = [r.score for r in rep.rows if r.score is not None]
    assert scores == sorted(scores)


def test_gap_and_change_respect_direction():
    rep = svc.build_report(svc.DEMO_READINGS)
    lac = rep.rows_by_key["bike_end_lactate"]          # 5.0 -> 4.5 mmol/L, target 4.0 (lower is better)
    assert lac.to_go == pytest.approx(-0.5) and lac.change == pytest.approx(-0.5) and lac.improved is True
    vo2 = rep.rows_by_key["run_vo2max"]                 # 80.5 -> 83, target 84
    assert vo2.to_go == pytest.approx(1.0) and vo2.improved is True
    wkg = rep.rows_by_key["bike_wkg_max_la_clearance"]  # 4.4 -> 4.2
    assert wkg.improved is False
    assert rep.rows_by_key["run_lactate_rise"].margin == pytest.approx(0.1)


def test_chart_colours_follow_the_benchmark():
    rep = svc.build_report([svc.Reading("bike_drafting_saving", date(2026, 1, 1), 40.0)])
    tech = next(c for c in rep.charts if c["key"] == "bike_technical")
    slots = {s["key"]: s["slot"] for s in tech["series"]}
    assert slots["bike_drafting_saving"] == 2 and slots["bike_watt_per_cda"] == 0
    assert "Watts per CdA" in tech["untested"]


def test_formatting():
    b = svc.BY_KEY
    assert svc.fmt_value(b["bike_drafting_saving"], 45) == "45%"
    assert svc.fmt_value(b["swim_economy"], 93.937) == "93.9% of default"
    assert svc.fmt_value(b["bike_watt_per_cda"], 1062.07) == "1,062 W/m²"
    assert svc.fmt_delta(b["swim_economy"], -0.5) == "−0.5 pts"
    assert svc.fmt_delta(b["bike_last5_pct_vo2max"], 1.0, signed=False) == "1 pt"
    assert svc.fmt_delta(b["run_vo2max"], 1.0) == "+1.0 ml/min/kg"
    assert svc.display_name("Keller norland") == "Keller Norland"
    assert svc.display_name("Jimena De La Pena") == "Jimena De La Pena"


# ---- Passwords & throttle --------------------------------------------------

def test_password_hashing():
    h = auth.hash_password("correct horse battery")
    assert h.startswith("scrypt$") and "correct" not in h
    assert auth.verify_password("correct horse battery", h)
    assert not auth.verify_password("wrong password!", h)
    assert not auth.verify_password("anything", "not-a-hash")
    assert auth.hash_password("same") != auth.hash_password("same")     # salted


def test_one_row_per_person_with_two_trainingpeaks_accounts():
    # Same World Triathlon id 500 for athletes 46 and 47: keep the one with results,
    # else the most recently active, else the lowest id. Athlete 9 has no WT id.
    mapped = [(47, "Dup", 500), (46, "Dup", 500), (9, "Solo", None)]
    recent = {46: date(2026, 9, 30), 47: date(2025, 9, 3)}
    assert sorted(svc.one_per_person(mapped, {}, recent)) == [(9, "Solo"), (46, "Dup")]
    assert sorted(svc.one_per_person(mapped, {47: 1}, recent)) == [(9, "Solo"), (47, "Dup")]
    assert sorted(svc.one_per_person(mapped, {}, {})) == [(9, "Solo"), (46, "Dup")]


def test_failed_login_throttle():
    auth.clear_failures("x@example.org")
    for _ in range(auth.MAX_FAILURES):
        assert not auth.is_locked("x@example.org")
        auth.record_failure("x@example.org")
    assert auth.is_locked("x@example.org")
    auth.clear_failures("x@example.org")


# ---- Pages -----------------------------------------------------------------

@pytest.fixture
def stub_data(monkeypatch):
    monkeypatch.setattr(svc, "podium_athletes", lambda: [
        {"id": 7, "name": "Test Athlete", "n_tests": 2},
        {"id": 8, "name": "Untested Athlete", "n_tests": 0},
    ])
    monkeypatch.setattr(svc, "load_readings", lambda aid: READINGS_7 if int(aid) == 7 else [])
    monkeypatch.setattr(svc, "athlete_name", lambda aid: "Test Athlete")


def _as(user):
    app.dependency_overrides[optional_portal_user] = lambda: user
    return TestClient(app)


@pytest.fixture(autouse=True)
def _reset():
    yield
    app.dependency_overrides.clear()
    auth._failures.clear()


def test_requires_login(monkeypatch):
    c = _as(None)
    r = c.get("/benchmarks", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/benchmarks/login"
    assert c.get("/partials/benchmarks/athlete", params={"athlete": "demo"}).status_code == 401
    assert "Sign in" in c.get("/benchmarks/login").text


def test_coach_page_defaults_to_first_athlete_with_results(stub_data):
    r = _as(COACH).get("/benchmarks")
    assert r.status_code == 200
    assert "Project Podium" in r.text and "Test Athlete" in r.text and "Untested Athlete" in r.text
    assert "No results yet" in r.text and svc.DEMO_NAME in r.text
    assert "98.0%" in r.text            # swim VO2max 78.4 / 80
    assert "+2.4 ml/min/kg · better" in r.text


def test_demo_partial(stub_data):
    r = _as(COACH).get("/partials/benchmarks/athlete", params={"athlete": "demo"})
    assert r.status_code == 200
    assert r.headers["HX-Push-Url"] == "/benchmarks?athlete=demo"
    assert "Example data from the Excel template" in r.text
    assert ">11<" in r.text and "of 17" in r.text
    assert "bm-chart-bike_technical" in r.text and "End-of-bike lactate" in r.text


def test_untested_athlete_shows_empty_state(stub_data):
    r = _as(COACH).get("/partials/benchmarks/athlete", params={"athlete": "8"})
    assert r.status_code == 200 and "No benchmark results recorded" in r.text


def test_athlete_sees_only_themselves(stub_data):
    c = _as(ATHLETE_USER)
    r = c.get("/benchmarks")
    assert r.status_code == 200 and "Test Athlete" in r.text and 'id="bm-athlete"' not in r.text
    assert c.get("/partials/benchmarks/athlete", params={"athlete": "demo"}).status_code == 403
    assert c.get("/partials/benchmarks/athlete", params={"athlete": "8"}).status_code == 403
    assert c.get("/benchmarks", params={"athlete": "8"}).status_code == 403


def test_login_flow(monkeypatch, stub_data):
    monkeypatch.setattr(auth, "authenticate",
                        lambda email, pw: COACH if (email, pw) == ("coach@example.org", "right-password") else None)
    monkeypatch.setattr(auth, "get_identity", lambda uid: COACH if uid == COACH.id else None)
    c = TestClient(app)
    bad = c.post("/benchmarks/login", data={"email": "coach@example.org", "password": "nope"}, follow_redirects=False)
    assert bad.status_code == 401 and "incorrect" in bad.text
    ok = c.post("/benchmarks/login", data={"email": "coach@example.org", "password": "right-password"},
                follow_redirects=False)
    assert ok.status_code == 303 and ok.headers["location"] == "/benchmarks"
    assert c.get("/benchmarks").status_code == 200
    c.post("/benchmarks/logout", follow_redirects=False)
    assert c.get("/benchmarks", follow_redirects=False).status_code == 303


def test_login_lockout(monkeypatch):
    monkeypatch.setattr(auth, "authenticate", lambda email, pw: None)
    c = TestClient(app)
    for _ in range(auth.MAX_FAILURES):
        assert c.post("/benchmarks/login", data={"email": "a@example.org", "password": "x"}).status_code == 401
    r = c.post("/benchmarks/login", data={"email": "a@example.org", "password": "x"})
    assert r.status_code == 429 and "Too many" in r.text
