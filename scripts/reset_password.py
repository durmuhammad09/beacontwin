"""
Give a user a new temporary password from the server (3.12), for an owner who is locked out and cannot use
"Forgot password?" (for example before email is set up). Prints the temporary password once; every session of the
user ends, a sign-in lock is cleared, and two-step sign-in (if on) still applies. Ask the user to change the password
under My account right after signing in. Written to the audit log (TEMPORARY_PASSWORD_SET, never the password).

    py scripts/reset_password.py --email owner@customer.example.com

Check who is asking first (for example call them back on the number you have on file): this gives access to the
whole company.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()

from core import password_reset  # noqa: E402
from database.models import User  # noqa: E402
from database.session import SessionLocal, utcnow  # noqa: E402
from security.audit import create_audit_log  # noqa: E402
from security.auth_service import revoke_all_sessions  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--email", required=True)
    args = parser.parse_args(argv)

    with SessionLocal() as db:
        user = db.query(User).filter(User.email == args.email.strip().lower()).first()

        if not password_reset.can_reset(user):
            print("Nothing changed: No active password account with that email (SSO-only accounts sign in with SSO).")
            return 1

        temporary = password_reset.temporary_password()
        password_reset.set_password(user, temporary, utcnow())
        db.commit()
        revoke_all_sessions(db, user.id)
        user_id, company_id, role = user.id, user.company_id, user.role

    create_audit_log(
        company_id=company_id, user_id=None, action="TEMPORARY_PASSWORD_SET", method="CLI",
        path="scripts/reset_password.py", status_code=200, details=f"target_user_id={user_id}",
    )
    print(f"Password replaced for user {user_id} ({role}) of company {company_id}; every session was ended.")
    print(f"Temporary password: {temporary}")
    print("Give it to the user over a trusted channel and ask them to change it under My account.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
