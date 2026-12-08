"""Token vault: the ONLY place where a token like [PERSON_007] can be turned back into a real value.

- Values are encrypted at rest (Fernet / AES-128-CBC + HMAC) with a key kept in vault/vault.key (gitignored).
- Lookups use an HMAC of the normalised value, so the same person always gets the same token.
- Only the staff web app (after sign-in, server-side permission check) calls reveal().
  The AI pipeline never imports this for revealing; it only ever sees tokens.
"""
import hashlib
import hmac
import re
import sqlite3
import threading

from cryptography.fernet import Fernet

from ..config import VAULT_DB, VAULT_KEY_FILE


def _load_key():
    if not VAULT_KEY_FILE.exists():
        VAULT_KEY_FILE.write_bytes(Fernet.generate_key())
    return VAULT_KEY_FILE.read_bytes()


def _norm(v: str) -> str:
    return re.sub(r"[\s.,]+", " ", v or "").strip().lower()


class Vault:
    def __init__(self, path=VAULT_DB):
        self.key = _load_key()
        self.f = Fernet(self.key)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.Lock()
        self.db.execute("""CREATE TABLE IF NOT EXISTS tokens(
            token TEXT PRIMARY KEY, kind TEXT, h TEXT, enc BLOB, UNIQUE(kind, h))""")
        self.db.commit()

    def _h(self, kind, value):
        return hmac.new(self.key, f"{kind}|{_norm(value)}".encode(), hashlib.sha256).hexdigest()

    def token_for(self, kind: str, value: str, preferred: str | None = None) -> str:
        h = self._h(kind, value)
        with self.lock:
            row = self.db.execute("SELECT token FROM tokens WHERE kind=? AND h=?", (kind, h)).fetchone()
            if row:
                return row[0]
            if preferred:
                tok = preferred
                if self.db.execute("SELECT 1 FROM tokens WHERE token=?", (tok,)).fetchone():
                    return tok   # same entity already stored under another spelling
            else:
                n = self.db.execute("SELECT COUNT(*) FROM tokens WHERE kind=?", (kind,)).fetchone()[0] + 1
                tok = f"[{kind}_{n:03d}]"
                while self.db.execute("SELECT 1 FROM tokens WHERE token=?", (tok,)).fetchone():
                    n += 1
                    tok = f"[{kind}_{n:03d}]"
            self.db.execute("INSERT INTO tokens VALUES(?,?,?,?)",
                            (tok, kind, h, self.f.encrypt(value.encode())))
            self.db.commit()
            return tok

    def add_alias(self, kind: str, value: str, token: str):
        """Store another spelling of an entity under an existing token (keeps the first spelling for reveal)."""
        h = self._h(kind, value)
        with self.lock:
            if not self.db.execute("SELECT 1 FROM tokens WHERE kind=? AND h=?", (kind, h)).fetchone():
                if not self.db.execute("SELECT 1 FROM tokens WHERE token=?", (token,)).fetchone():
                    self.db.execute("INSERT INTO tokens VALUES(?,?,?,?)",
                                    (token, kind, h, self.f.encrypt(value.encode())))
                    self.db.commit()

    def reveal(self, token: str) -> str | None:
        row = self.db.execute("SELECT enc FROM tokens WHERE token=?", (token,)).fetchone()
        return self.f.decrypt(row[0]).decode() if row else None

    def reveal_text(self, text: str) -> str:
        return re.sub(r"\[[A-Z]+_[A-Z0-9_]+\]", lambda m: self.reveal(m.group(0)) or m.group(0), text or "")

    def all_values(self):
        """(token, kind, value) for leak scanning. Kept in memory only, never logged."""
        for tok, kind, enc in self.db.execute("SELECT token, kind, enc FROM tokens"):
            yield tok, kind, self.f.decrypt(enc).decode()

    def delete_token(self, token: str):
        """Right-to-erasure / retention: removing the token makes re-identification impossible."""
        with self.lock:
            self.db.execute("DELETE FROM tokens WHERE token=?", (token,))
            self.db.commit()
