"""Manage logins for the Project Podium benchmark dashboard (/benchmarks).

Roles: admin and coach see every Project Podium athlete; athlete sees only the
athlete their account is linked to. Passwords are prompted for (never passed
on the command line) and must be at least 10 characters.

Usage:
    python scripts/portal_users.py add --email coach@example.org --name "Jane Coach" --role coach
    python scripts/portal_users.py add --email athlete@example.org --role athlete --athlete "Braxton Legg"
    python scripts/portal_users.py set-password --email coach@example.org
    python scripts/portal_users.py disable --email coach@example.org
    python scripts/portal_users.py enable --email coach@example.org
    python scripts/portal_users.py list

Add --password-stdin to read the password from standard input instead of a prompt.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.data.db import init_db  # noqa: E402
from app.services import benchmarks as bm  # noqa: E402
from app.services import portal_auth as auth  # noqa: E402


def _read_password(from_stdin: bool) -> str:
    if from_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("Password: ")
    if getpass.getpass("Repeat password: ") != first:
        raise SystemExit("Passwords don't match.")
    return first


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")   # Windows consoles can't print some symbols (≤, −)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    add = sub.add_parser("add", help="create an account")
    add.add_argument("--email", required=True)
    add.add_argument("--name")
    add.add_argument("--role", choices=auth.ROLES, default="coach")
    add.add_argument("--athlete", help="athlete name to link (required for --role athlete)")
    add.add_argument("--password-stdin", action="store_true")

    for name in ("set-password", "disable", "enable"):
        p = sub.add_parser(name)
        p.add_argument("--email", required=True)
        if name == "set-password":
            p.add_argument("--password-stdin", action="store_true")

    sub.add_parser("list", help="list accounts")
    args = ap.parse_args(argv)

    init_db()   # make sure portal_users exists
    try:
        if args.cmd == "add":
            athlete_id = None
            if args.athlete:
                athlete_id, athlete_label = bm.find_athlete(args.athlete)
                print(f"Linking to athlete: {athlete_label} (id {athlete_id})")
            ident = auth.create_user(args.email, _read_password(args.password_stdin), name=args.name,
                                     role=args.role, athlete_id=athlete_id)
            print(f"Created {ident.role} account for {ident.email}.")
        elif args.cmd == "set-password":
            auth.set_password(args.email, _read_password(args.password_stdin))
            print(f"Password updated for {args.email}.")
        elif args.cmd in ("disable", "enable"):
            auth.set_active(args.email, args.cmd == "enable")
            print(f"{args.email} {args.cmd}d.")
        elif args.cmd == "list":
            users = auth.list_users()
            if not users:
                print("No accounts yet.")
            for u in users:
                state = "active" if u.is_active else "DISABLED"
                linked = f" athlete_id={u.athlete_id}" if u.athlete_id else ""
                last = u.last_login_at.strftime("%Y-%m-%d") if u.last_login_at else "never"
                print(f"{u.email:<36} {u.role:<8} {state:<9} last login {last}{linked}")
    except (ValueError, LookupError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
