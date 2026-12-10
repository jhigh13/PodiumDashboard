"""Load athletes' LA28 benchmark results from a CSV into the database.

Previews by default; nothing is written until you add --apply. Any bad row
stops the whole import, so a file is loaded completely or not at all.
Re-running the same file is safe: existing results are updated, not duplicated.

CSV columns (header row required):
    athlete     athlete name as in the dashboard, e.g. Braxton Legg, or an athlete id such as #46
                (needed only when two athletes share a name)
    test_date   YYYY-MM-DD
    metric      a metric key (see --list-metrics)
    value       number, in the metric's unit
    source      optional, e.g. "INSCYD bike test PDF"
    note        optional

Keep extracted files in data/benchmarks/ (git-ignored: athlete data).

Usage:
    python scripts/import_benchmarks.py --list-metrics
    python scripts/import_benchmarks.py data/benchmarks/results.csv
    python scripts/import_benchmarks.py data/benchmarks/results.csv --apply
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import benchmarks as bm  # noqa: E402

REQUIRED = ("athlete", "test_date", "metric", "value")


def parse_csv(path: Path) -> tuple[list[tuple[int, str, bm.Reading]], set[str], list[str]]:
    """Return (line, athlete name, reading) rows, every athlete name seen, and errors with line numbers."""
    rows: list[tuple[int, str, bm.Reading]] = []
    names: set[str] = set()
    errors: list[str] = []
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        header = [h.strip().lower() for h in (reader.fieldnames or [])]
        missing = [c for c in REQUIRED if c not in header]
        if missing:
            return [], set(), [f"Missing column(s): {', '.join(missing)}"]
        for line, raw in enumerate(reader, start=2):
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
            if not any(row.values()):
                continue
            athlete, metric = " ".join(row["athlete"].split()), row["metric"]
            ok = True
            if athlete:
                names.add(athlete)
            else:
                errors.append(f"line {line}: athlete is empty")
                ok = False
            if metric not in bm.BY_KEY:
                errors.append(f"line {line}: unknown metric {metric!r}")
                ok = False
            try:
                d = date.fromisoformat(row["test_date"])
            except ValueError:
                errors.append(f"line {line}: test_date {row['test_date']!r} is not YYYY-MM-DD")
                ok = False
            try:
                value = float(row["value"].rstrip("%").replace(",", ""))
            except ValueError:
                errors.append(f"line {line}: value {row['value']!r} is not a number")
                ok = False
            if ok:
                rows.append((line, athlete, bm.Reading(metric, d, value, row.get("source") or None,
                                                       note=row.get("note") or None)))
    return rows, names, errors


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")   # Windows consoles can't print some symbols (≤, −)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", nargs="?", type=Path)
    ap.add_argument("--apply", action="store_true", help="write to the database (default: preview only)")
    ap.add_argument("--list-metrics", action="store_true")
    ap.add_argument("--entered-by", default="import_benchmarks.py")
    args = ap.parse_args(argv)

    if args.list_metrics:
        for b in bm.BENCHMARKS:
            print(f"{b.key:<28} {b.sport:<5} {b.unit:<13} {b.label}  [{b.criterion}]")
        return 0
    if not args.csv:
        ap.error("give a CSV path, or --list-metrics")

    rows, names, errors = parse_csv(args.csv)
    resolved: dict[str, tuple[int, str]] = {}          # lower-case name -> (athlete id, display name)
    for name in sorted(names, key=str.lower):
        if name.lower() in resolved:
            continue
        try:
            resolved[name.lower()] = bm.find_athlete(name)
        except LookupError as e:
            errors.append(str(e))

    by_athlete: dict[int, list[bm.Reading]] = defaultdict(list)
    labels: dict[int, str] = {}
    first_line: dict[tuple[int, str, date], int] = {}
    for line, name, r in rows:
        if name.lower() not in resolved:
            continue
        athlete_id, label = resolved[name.lower()]
        key = (athlete_id, r.metric_key, r.test_date)
        if key in first_line:
            errors.append(f"line {line}: duplicate of line {first_line[key]} ({label} / {r.metric_key} / {r.test_date})")
            continue
        first_line[key] = line
        by_athlete[athlete_id].append(r)
        labels[athlete_id] = label

    if errors:
        print("Not imported. Fix these and re-run:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    if args.apply:
        from app.data.db import init_db
        init_db()   # creates benchmark_results if this runs before the app has started once

    for athlete_id, readings in by_athlete.items():
        label = labels[athlete_id]
        report = bm.build_report(readings)
        dates = sorted({r.test_date for r in readings})
        print(f"\n{label} (id {athlete_id}): {len(readings)} values, {len(dates)} test date(s) "
              f"{dates[0]} to {dates[-1]}; {report.achieved}/{report.total} benchmarks met in this file")
        for r in sorted(readings, key=lambda r: (r.test_date, r.metric_key)):
            b = bm.BY_KEY[r.metric_key]
            s = bm.score(b, r.value)
            pct = f"{s * 100:6.1f}%" if s is not None else "     –"
            print(f"  {r.test_date}  {b.sport:<5} {b.label:<32} {bm.fmt_value(b, r.value):>22}  {pct}")
        if args.apply:
            counts = bm.upsert_readings(athlete_id, readings, entered_by=args.entered_by)
            print(f"  -> saved: {counts['inserted']} new, {counts['updated']} updated, {counts['unchanged']} unchanged")

    if not args.apply:
        print("\nPreview only. Re-run with --apply to save.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
