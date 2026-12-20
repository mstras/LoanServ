"""Let someone back in from the server's command line, when nobody who can sign in is able to help them.

    docker compose exec loanserv python -m app.staff reset-2fa you@example.com
    docker compose exec loanserv python -m app.staff reset-password you@example.com
"""
import argparse
import secrets
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.staff", description="Reset a staff user's sign-in.")
    ap.add_argument("action", choices=("reset-2fa", "reset-password"))
    ap.add_argument("email")
    args = ap.parse_args(argv)
    from . import models  # noqa: F401 — company tables must be known before a company database is opened
    from .companies import bootstrap
    from .db import SystemSession
    from .services import staff_auth
    from .services.ledger import acting_as
    from .system_models import User
    bootstrap()
    sdb = SystemSession()
    try:
        user = sdb.query(User).filter(User.email == args.email.strip().lower()).first()
        if not user:
            print(f"There's no user {args.email}.", file=sys.stderr)
            return 1
        with acting_as("Server command line"):
            if args.action == "reset-2fa":
                staff_auth.reset_twofa(sdb, user)
                sdb.commit()
                staff_auth.record(None, user.email, "staff.2fa_reset", f"for {user.email}", user=user, by="Server command line")
                print(f"Two-factor sign-in is off for {user.email}. They can sign in with their password.")
            else:
                temp = "-".join(secrets.token_hex(3) for _ in range(3))
                staff_auth.set_password(sdb, user, temp, must_change=True)
                sdb.commit()
                staff_auth.record(None, user.email, "staff.password_changed", f"for {user.email}", user=user, by="Server command line")
                print(f"Temporary password for {user.email}: {temp}\nThey choose a new one when they sign in.")
    finally:
        sdb.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
