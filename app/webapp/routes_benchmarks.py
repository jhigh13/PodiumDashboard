"""Project Podium LA28 benchmark dashboard (``/benchmarks``).

Each athlete's swim, bike and run test results as % of the LA28 gold-medal
benchmarks (definitions and scoring: ``app/services/benchmarks.py``).

Login is email + password (``portal_users``), separate from TrainingPeaks OAuth:
admin/coach accounts see every Project Podium athlete plus the demo athlete;
athlete accounts see only themselves.

Wire-up: ``register_benchmark_routes(app, templates)`` from ``create_app()``.
"""
from __future__ import annotations

import json
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.services import benchmarks as svc
from app.services import portal_auth as auth

SESSION_KEY = "portal_user_id"


def optional_portal_user(request: Request) -> auth.PortalIdentity | None:
    raw = request.session.get(SESSION_KEY)
    if not raw:
        return None
    try:
        ident = auth.get_identity(int(raw))
    except (TypeError, ValueError):
        ident = None
    if ident is None:
        request.session.pop(SESSION_KEY, None)
    return ident


def require_portal_user(user: auth.PortalIdentity | None = Depends(optional_portal_user)) -> auth.PortalIdentity:
    if user is None:
        raise HTTPException(status_code=401, detail="Not logged in")
    return user


def _json_for_script(obj) -> str:
    """JSON safe to inline inside a <script> tag."""
    return (json.dumps(obj, default=str)
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))


def _options(user: auth.PortalIdentity) -> list[dict]:
    """Athletes this user may open, as [{"key", "name", "n_tests"}]."""
    if user.can_see_all:
        opts = [{"key": str(a["id"]), "name": a["name"], "n_tests": a["n_tests"]} for a in svc.podium_athletes()]
        opts.append({"key": svc.DEMO_KEY, "name": svc.DEMO_NAME,
                     "n_tests": len({r.test_date for r in svc.DEMO_READINGS})})
        return opts
    if user.athlete_id:
        return [{"key": str(user.athlete_id), "name": svc.athlete_name(user.athlete_id), "n_tests": 0}]
    return []


def _default_key(options: list[dict]) -> str | None:
    real = [o for o in options if o["key"] != svc.DEMO_KEY]
    with_data = [o for o in real if o["n_tests"]]
    if with_data:
        return with_data[0]["key"]
    if any(o["key"] == svc.DEMO_KEY for o in options):
        return svc.DEMO_KEY
    return options[0]["key"] if options else None


def _panel_context(request: Request, key: str, options: list[dict]) -> dict:
    opt = next((o for o in options if o["key"] == key), None)
    if opt is None:
        raise HTTPException(status_code=403, detail="You don't have access to this athlete")
    is_demo = key == svc.DEMO_KEY
    readings = svc.DEMO_READINGS if is_demo else svc.load_readings(int(key))
    report = svc.build_report(readings)
    return {
        "request": request,
        "athlete": opt,
        "is_demo": is_demo,
        "report": report,
        "charts_json": _json_for_script(report.charts),
        "swim_default_vo2": svc.SWIM_DEFAULT_VO2,
        "run_default_vo2": svc.RUN_DEFAULT_VO2,
    }


def register_benchmark_routes(app: FastAPI, templates: Jinja2Templates) -> None:
    templates.env.globals["bm_num"] = svc.fmt_number
    templates.env.globals["bm_value"] = svc.fmt_value
    templates.env.globals["bm_delta"] = svc.fmt_delta
    templates.env.globals["bm_date"] = lambda d: d.strftime("%d %b %Y") if d else "–"

    def _login_page(request: Request, *, error: str | None = None, email: str = "", status_code: int = 200):
        return templates.TemplateResponse(request, "benchmarks_login.html", {
            "title": "Sign in · Project Podium", "error": error, "email": email,
        }, status_code=status_code)

    @app.get("/benchmarks/login", response_class=HTMLResponse)
    def benchmarks_login(request: Request, user=Depends(optional_portal_user)):
        if user is not None:
            return RedirectResponse(url="/benchmarks", status_code=303)
        return _login_page(request)

    @app.post("/benchmarks/login", response_class=HTMLResponse)
    def benchmarks_login_submit(request: Request, email: str = Form(""), password: str = Form("")):
        key = (email or "").strip().lower()
        if auth.is_locked(key):
            return _login_page(request, email=email, status_code=429,
                               error="Too many failed attempts. Try again in 15 minutes.")
        ident = auth.authenticate(email, password)
        if ident is None:
            auth.record_failure(key)
            return _login_page(request, email=email, status_code=401, error="Email or password is incorrect.")
        auth.clear_failures(key)
        request.session[SESSION_KEY] = ident.id
        return RedirectResponse(url="/benchmarks", status_code=303)

    @app.post("/benchmarks/logout")
    def benchmarks_logout(request: Request):
        request.session.pop(SESSION_KEY, None)
        return RedirectResponse(url="/benchmarks/login", status_code=303)

    @app.get("/benchmarks", response_class=HTMLResponse)
    def benchmarks_page(request: Request, athlete: str | None = None, user=Depends(optional_portal_user)):
        if user is None:
            return RedirectResponse(url="/benchmarks/login", status_code=303)
        options = _options(user)
        key = athlete or _default_key(options)
        ctx = {"title": "LA28 benchmarks · Project Podium", "user": user, "options": options, "selected": key}
        if key:
            ctx.update(_panel_context(request, key, options))
        return templates.TemplateResponse(request, "benchmarks.html", ctx)

    @app.get("/partials/benchmarks/athlete", response_class=HTMLResponse)
    def benchmarks_athlete(request: Request, athlete: str, user=Depends(require_portal_user)):
        resp = templates.TemplateResponse(request, "partials/bm_athlete.html",
                                          _panel_context(request, athlete, _options(user)))
        resp.headers["HX-Push-Url"] = "/benchmarks?" + urlencode({"athlete": athlete})
        return resp
