"""Account setup from the command line (no default passwords anywhere).

    python -m fha.app.manage create-user --role admin --username admin1 --email admin1@selatbestari.test
    python -m fha.app.manage reset-password --username admin1
    (the password is asked for interactively and never echoed)
"""
import argparse
import getpass

from . import store as S


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["create-user", "reset-password"])
    ap.add_argument("--username", required=True)
    ap.add_argument("--role", choices=S.ROLES)
    ap.add_argument("--email", default="")
    ap.add_argument("--name", default="")
    a = ap.parse_args()
    pw = getpass.getpass("Password (min 10 chars): ")
    if pw != getpass.getpass("Repeat password: "):
        raise SystemExit("Passwords do not match.")
    db = S.connect()
    if a.cmd == "reset-password":
        if len(pw) < 10:
            raise SystemExit("Password must be at least 10 characters.")
        import bcrypt
        n = db.execute("UPDATE users SET pw_hash=? WHERE username=?",
                       (bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode(), a.username)).rowcount
        if not n:
            raise SystemExit(f"No user '{a.username}'.")
        S.audit(db, "cli", "PASSWORD_RESET", a.username)
        print(f"password reset for '{a.username}'")
        return
    if not a.role:
        raise SystemExit("--role is required for create-user")
    S.create_user(db, a.username, pw, a.role, a.name, a.email)
    S.audit(db, "cli", "USER_CREATE", a.username, a.role)
    print(f"created {a.role} '{a.username}'")


if __name__ == "__main__":
    main()
