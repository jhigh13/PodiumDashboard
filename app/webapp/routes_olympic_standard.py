"""Olympic Standard routes (`/standard`, coaches only).

How far each athlete is from an Olympic medal (and the U23 waypoint), in race
terms and INSCYD physiology, plus the levers. Data: ``os_*`` tables built by
triathlon-db ``scripts/build_olympic_standard.py``.

Wire-up: ``register_olympic_standard_routes(app, templates, require_coach=require_coach)``
from ``app/webapp/app.py::create_app()`` (require_coach injected to avoid a circular import).
"""
from __future__ import annotations

import json

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.services import olympic_standard as svc
from app.utils.timefmt import seconds_to_mmss


def _signed(v, dec: int = 0) -> str:
    if v is None:
        return "–"
    return f"{v:+.{dec}f}"


_SHORT = [("World Triathlon Championship Finals", "WTCS Finals"), ("World Triathlon Championship Series", "WTCS"),
          ("World Triathlon Cup", "World Cup"), ("Triathlon Championships", "Champs"), ("Triathlon Cup", "Cup"),
          ("Olympic Games", "Olympics")]


def _short_event(name: str) -> str:
    out = str(name or "").split(" ", 1)[-1]          # drop the leading year
    for long, short in _SHORT:
        out = out.replace(long, short)
    return out


def _chart_json(obj) -> str:
    return json.dumps(obj, default=str)


def register_olympic_standard_routes(app: FastAPI, templates: Jinja2Templates, *, require_coach) -> None:
    templates.env.globals["os_signed"] = _signed
    templates.env.globals["os_mmss"] = seconds_to_mmss
    templates.env.globals["os_fmt_date"] = svc.fmt_date

    @app.get("/standard", response_class=HTMLResponse)
    def standard_page(request: Request, std: str = "olympic", _: int = Depends(require_coach)):
        std = std if std in svc.STANDARDS else "olympic"
        ok = svc.available()
        return templates.TemplateResponse("olympic_standard.html", {
            "request": request, "title": "Olympic Standard", "ok": ok, "std": std,
            "standards": svc.STANDARDS,
            "meta": svc.meta() if ok else {},
            "board": svc.board(std) if ok else [],
            "athletes": svc.athletes() if ok else [],
            "std_rows": svc.medal_standard("male") if ok else [],
        })

    @app.get("/partials/standard/athlete", response_class=HTMLResponse)
    def standard_athlete(request: Request, athlete: str, std: str = "olympic", _: int = Depends(require_coach)):
        std = std if std in svc.STANDARDS else "olympic"
        trend = svc.phys_trend(athlete)
        races = svc.race_rows(athlete, std)
        chart_races = [r for r in reversed(races) if r["run_to_std"] is not None]
        race_chart = {
            "x": [f'{_short_event(r["event"])} ({r["date"]:%b %y})' for r in chart_races],
            "swim": [r["swim_to_std"] for r in chart_races],
            "run": [r["run_to_std"] for r in chart_races],
            "level": [r["level"] for r in chart_races],
        }
        phys_chart = {m["label"] + f' ({m["unit"]})': m["series"] for m in trend
                      if m["col"] in ("vo2max_ml_kg_min", "at_w_kg")}
        sims = svc.sims(athlete)
        return templates.TemplateResponse("partials/os_athlete.html", {
            "request": request, "athlete": athlete, "std": std, "std_label": svc.STANDARDS[std],
            "trend": trend, "ranks": {m["col"]: svc.cohort_rank(m["col"], athlete) for m in trend},
            "levers": svc.levers(athlete, std), "reviews": svc.reviews(athlete),
            "races": races, "race_chart": _chart_json(race_chart), "phys_chart": _chart_json(phys_chart),
            "sims": sims, "first_sim": sims[0]["file"] if sims else None,
        })

    @app.get("/partials/standard/sim", response_class=HTMLResponse)
    def standard_sim(request: Request, file: str, _: int = Depends(require_coach)):
        series = svc.sim_series(file)
        meta = next((s for s in svc._rows("SELECT * FROM os_race_sim WHERE file = :f", f=file)), None)
        chart = {"t": [r["t_s"] / 60 for r in series], "power": [r["power_w"] for r in series],
                 "lab": [r["lab"] for r in series]}
        return templates.TemplateResponse("partials/os_sim.html", {
            "request": request, "sim": meta, "chart": _chart_json(chart),
        })
