"""Olympic Qualification (LA28) views for the /rankings page.

The Olympic tabs (categories 11 / 12) use their own table: counting-race mix
(distance + race type), average points per race and a no-Olympic-distance
warning instead of the World Rankings' points-at-risk columns, plus a
"simulate top 30 at max results" projection panel.

Wire-up: ``register_olympic_qualification_routes(app, templates)`` from
``create_app()``; ``partial_rankings_table`` and ``partial_rankings_breakdown``
in app.py hand Olympic categories to ``render_oq_table`` / ``render_oq_breakdown``.
"""
from __future__ import annotations

import math

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.data.triathlon_db import get_triathlon_engine
from app.services.olympic_qualification import (
    MAX_PER_PART,
    NO_OLY_FLAG_MIN,
    OLYMPIC_CATEGORIES,
    SPRINT_CAP,
    build_projection,
    load_breakdown,
    load_leaderboard,
)


def render_oq_table(request: Request, templates: Jinja2Templates, cat_id: int,
                    country: str, search: str, page: int, per_page: int) -> HTMLResponse:
    tri_engine = get_triathlon_engine()
    if not tri_engine:
        return HTMLResponse("<p>Triathlon database not configured.</p>")
    with tri_engine.connect() as conn:
        board = load_leaderboard(conn, cat_id)

    rows = board
    if country:
        rows = [r for r in rows if r["country"] == country]
    if search:
        s = search.lower()
        rows = [r for r in rows if s in (r["athlete_name"] or "").lower()]
    flagged = [r for r in rows if r["mix"]["no_oly_flag"]]

    total_count = len(rows)
    total_pages = max(1, math.ceil(total_count / per_page))
    start = (page - 1) * per_page
    return templates.TemplateResponse("partials/rankings_oq_table.html", {
        "request": request,
        "athletes": rows[start:start + per_page],
        "flagged": flagged,
        "cat_id": cat_id,
        "page": page,
        "per_page": per_page,
        "total_count": total_count,
        "total_pages": total_pages,
        "country": country,
        "search": search,
        "snapshot_date": board[0]["retrieved_at"] if board else None,
        "no_oly_min": NO_OLY_FLAG_MIN,
        "sprint_cap": SPRINT_CAP,
        "max_per_part": MAX_PER_PART,
    })


def render_oq_breakdown(request: Request, templates: Jinja2Templates, cat_id: int,
                        athlete_id: int) -> HTMLResponse:
    tri_engine = get_triathlon_engine()
    if not tri_engine:
        return HTMLResponse("<p>Triathlon database not configured.</p>")
    from sqlalchemy import text
    with tri_engine.connect() as conn:
        events = load_breakdown(conn, cat_id, [athlete_id])
        name_row = conn.execute(text("""
            SELECT athlete_name FROM athlete_rankings
            WHERE athlete_id = :aid AND ranking_cat_id = :cat_id
            ORDER BY retrieved_at DESC LIMIT 1
        """), {"aid": athlete_id, "cat_id": cat_id}).fetchone()
    events.sort(key=lambda e: (e.get("included") is False, -(e.get("points") or 0)))
    counting = [e for e in events if e.get("included") is not False]
    avg = sum(float(e["points"] or 0) for e in counting) / len(counting) if counting else None
    return templates.TemplateResponse("partials/rankings_oq_athlete_detail.html", {
        "request": request,
        "athlete_name": name_row[0] if name_row else f"Athlete {athlete_id}",
        "athlete_id": athlete_id,
        "cat_id": cat_id,
        "events": events,
        "counting": len(counting),
        "oly": sum(1 for e in counting if e["distance"] == "OLY"),
        "sprint": sum(1 for e in counting if e["distance"] == "SPRINT"),
        "avg_pts": avg,
        "max_per_part": MAX_PER_PART,
        "sprint_cap": SPRINT_CAP,
    })


def register_olympic_qualification_routes(app: FastAPI, templates: Jinja2Templates) -> None:

    @app.get("/partials/rankings_oq_projection", response_class=HTMLResponse)
    def partial_rankings_oq_projection(request: Request, cat_id: int = 11, country: str = ""):
        if cat_id not in OLYMPIC_CATEGORIES:
            return HTMLResponse("<p class='muted'>Projection is only available for the Olympic Qualification rankings.</p>")
        tri_engine = get_triathlon_engine()
        if not tri_engine:
            return HTMLResponse("<p>Triathlon database not configured.</p>")
        with tri_engine.connect() as conn:
            board = load_leaderboard(conn, cat_id)
        if not board:
            return HTMLResponse("<p class='muted'>No Olympic Qualification ranking data.</p>")
        return templates.TemplateResponse("partials/rankings_oq_projection.html", {
            "request": request,
            "cat_id": cat_id,
            "p": build_projection(board, highlight_country=country),
        })
