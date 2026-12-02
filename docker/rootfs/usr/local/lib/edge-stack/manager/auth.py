"""Single-operator setup and revocable, seven-day browser sessions."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

TTL = 7 * 24 * 60 * 60
TOKEN = re.compile(r"[0-9a-f]{64}")
USER = re.compile(r"[A-Za-z0-9_.@-]{1,64}")


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def valid_password(password: str) -> bool:
    return 0 < len(password.encode()) <= 256


def password_hash(password: str, salt: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000).hex()


class Auth:
    def __init__(self, data: Path):
        self.path = data / "login.sqlite3"

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=4)
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self, username: str = "", password: str = "") -> None:
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS owner (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    username TEXT NOT NULL, salt BLOB NOT NULL,
                    verifier TEXT NOT NULL, claim TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    verifier TEXT PRIMARY KEY, expires INTEGER NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM owner").fetchone():
                if username and password:
                    salt = secrets.token_bytes(16)
                    db.execute("INSERT INTO owner VALUES (1, ?, ?, ?, '')",
                               (username, salt, password_hash(password, salt)))
                else:
                    db.execute("INSERT INTO owner VALUES (1, '', X'', '', ?)", (secrets.token_hex(16),))
        os.chmod(self.path, 0o600)

    def identity(self) -> tuple[str, str]:
        with self.connect() as db:
            return db.execute("SELECT username, claim FROM owner").fetchone()

    def reset(self) -> None:
        with self.connect() as db:
            db.execute("UPDATE owner SET username='', salt=X'', verifier='', claim=? WHERE id=1",
                       (secrets.token_hex(16),))
            db.execute("DELETE FROM sessions")

    @staticmethod
    def issue(db) -> str:
        now = int(time.time())
        token = secrets.token_hex(32)
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT INTO sessions VALUES (?, ?)", (digest(token), now + TTL))
        return token

    def claim(self, code: str, username: str, password: str) -> str:
        if not USER.fullmatch(username) or not valid_password(password):
            return ""
        if not re.fullmatch(r"[0-9a-f]{32}", code):
            return ""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            expected, = db.execute("SELECT claim FROM owner").fetchone()
            if not expected or not hmac.compare_digest(expected, code):
                return ""
            salt = secrets.token_bytes(16)
            db.execute("UPDATE owner SET username=?, salt=?, verifier=?, claim='' WHERE id=1",
                       (username, salt, password_hash(password, salt)))
            return self.issue(db)

    def login(self, username: str, password: str) -> str:
        if not USER.fullmatch(username) or not valid_password(password):
            return ""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            user, salt, verifier = db.execute("SELECT username, salt, verifier FROM owner").fetchone()
            if not user:
                return ""
            valid = hmac.compare_digest(verifier, password_hash(password, salt))
            return self.issue(db) if valid and hmac.compare_digest(username, user) else ""

    def active(self, token: str) -> bool:
        if not TOKEN.fullmatch(token):
            return False
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM sessions WHERE verifier=? AND expires>?",
                                   (digest(token), int(time.time()))).fetchone())

    def logout(self, token: str) -> None:
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE verifier=?", (digest(token),))
