#!/usr/bin/env python3
"""Grant or revoke the admin role for an existing account. Local operator only.

Run this through ``scripts/make-admin.sh`` so the repository's ``.env`` and
virtualenv are used:

    ./scripts/make-admin.sh owner@example.com
    ./scripts/make-admin.sh --demote owner@example.com

The account must already exist (register normally on the web first).
"""

from __future__ import annotations

import argparse
import sys

import aab_db as db
from aab_core import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="email of an existing account")
    parser.add_argument("--demote", action="store_true",
                        help="set the role back to user instead of admin")
    args = parser.parse_args(argv)

    email = args.email.strip().lower()
    role = "user" if args.demote else "admin"
    settings = Settings.load()
    engine = db.make_engine(settings.database_url)
    db.init_db(engine)

    with engine.begin() as conn:
        user = db.get_user_by_email(conn, email)
        if user is None:
            print(f"No account with email {email}", file=sys.stderr)
            return 1
        updated = db.update_user_role(conn, user["id"], role)
        db.record_audit(conn, actor="local-cli", action="user.role",
                        target_type="user", target_id=user["id"],
                        after={"role": role})

    print(f"{updated['email']}: role={updated['role']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
