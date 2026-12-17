#!/usr/bin/env python3
"""Change a user's sign-in email, keeping their role, password and history.

Use this when someone's email address changes (e.g. the admin moving from one
domain to another). The account keeps its id, role, password and active flag,
so photos/claims/notes already attributed to them stay linked and they sign in
with the new address exactly as before.

Run it on the Mac that holds data/app.db, with the app's venv:

    cd ~/vmedical-agent
    .venv/bin/python rename_user.py OLD@email NEW@email            # preview
    .venv/bin/python rename_user.py OLD@email NEW@email --apply     # write

If the NEW email already has an account (e.g. the person already signed in with
it once), pass --merge to fold it into one: the surviving account takes the
higher of the two roles, keeps a password if either had one, is set active, and
the leftover duplicate is removed.

Preview-first and safe to re-run. After applying, also update the .env on the
Mac (SUPER_ADMIN_EMAIL / EXTRA_ALLOWED_EMAILS) if the old email is listed there,
then restart the app — see the notes this script prints.
"""
import argparse
import sys

import config
import db

# Higher index = more privileged; used to pick the surviving role on --merge.
_ROLE_RANK = {"team_member": 0, "spa_manager": 1, "super_admin": 2}


def _fmt(u: dict) -> str:
    pw = "password set" if u.get("password_hash") else "no password"
    act = "active" if u.get("active") else "disabled"
    return f"{u['email']}  (role={u['role']}, {act}, {pw})"


def main() -> int:
    ap = argparse.ArgumentParser(description="Rename a user's sign-in email.")
    ap.add_argument("old_email", help="the current email")
    ap.add_argument("new_email", help="the email to change it to")
    ap.add_argument("--apply", action="store_true", help="write the change (default previews)")
    ap.add_argument("--merge", action="store_true",
                    help="if the new email already has an account, fold the two into one")
    args = ap.parse_args()

    db.init_db()
    old_email = args.old_email.strip().lower()
    new_email = args.new_email.strip().lower()

    if "@" not in new_email:
        print(f"'{new_email}' doesn't look like an email address.")
        return 2
    if old_email == new_email:
        print("Old and new email are the same — nothing to do.")
        return 0

    old = db.get_user_by_email(old_email)
    new = db.get_user_by_email(new_email)

    if not old and new:
        print(f"Nothing to do: no account for {old_email}, and {new_email} already exists:")
        print(f"  {_fmt(new)}")
        return 0
    if not old:
        print(f"No account found for {old_email}. Current users:")
        for u in db.list_users():
            print(f"  {_fmt(u)}")
        return 1

    print(f"Old account: {_fmt(old)}")

    # Simple rename — the new email is free.
    if not new:
        print(f"New email:   {new_email}  (free)")
        print()
        print(f"Plan: rename {old_email} -> {new_email}, keeping role '{old['role']}', "
              f"password and active flag.")
        if not args.apply:
            print("\nPreview only. Re-run with --apply to write.")
            return 0
        db.rename_user(old_email, new_email)
        print(f"\nDone. {new_email} now signs in with the old account.")
        _env_notes(old_email, new_email)
        return 0

    # The new email already has an account.
    print(f"New account: {_fmt(new)}  <-- already exists")
    if not args.merge:
        print("\nThe new email already has an account. Re-run with --merge to fold the two "
              "into one (keeps the higher role, keeps a password if either had one, "
              "sets it active, removes the duplicate).")
        return 1

    best_role = max(old["role"], new["role"], key=lambda r: _ROLE_RANK.get(r, 0))
    keep_pw = new.get("password_hash") or old.get("password_hash")
    print()
    print(f"Plan (merge): keep {new_email}; set role '{best_role}', "
          f"{'keep/copy password' if keep_pw else 'no password'}, set active; "
          f"delete duplicate {old_email}.")
    if not args.apply:
        print("\nPreview only. Re-run with --apply --merge to write.")
        return 0

    if new["role"] != best_role:
        db.set_user_role(new_email, best_role)
    if keep_pw and not new.get("password_hash"):
        db.set_user_password(new_email, keep_pw)
    if not new.get("active"):
        db.set_user_active(new_email, True)
    db.delete_user(old_email)
    print(f"\nDone. {new_email} is the single account (role '{best_role}'); "
          f"{old_email} removed.")
    _env_notes(old_email, new_email)
    return 0


def _env_notes(old_email: str, new_email: str) -> None:
    """Flag any .env settings that still reference the old email."""
    hits = []
    if config.SUPER_ADMIN_EMAIL == old_email:
        hits.append("SUPER_ADMIN_EMAIL")
    if old_email in config.EXTRA_ALLOWED_EMAILS:
        hits.append("EXTRA_ALLOWED_EMAILS")
    print()
    if hits:
        print("IMPORTANT — the .env on this Mac still points at the old email:")
        for h in hits:
            print(f"  - {h} lists {old_email}")
        print(f"Edit ~/vmedical-agent/.env, replace {old_email} with {new_email} in "
              f"those line(s), then restart the app so it takes effect:")
    else:
        print("No .env setting references the old email, so nothing else to change there. "
              "If you want the new email recorded as the owner, set SUPER_ADMIN_EMAIL to it. "
              "After any .env edit, restart the app:")
    print("  bash ~/vmedical-agent/macmini/restart.command")


if __name__ == "__main__":
    sys.exit(main())
