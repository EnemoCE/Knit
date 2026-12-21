# SPDX-License-Identifier: AGPL-3.0-only
"""Authentication index. A journal belongs to exactly one verified account."""
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import budget
from .origin import registration_open

_session = ContextVar("knit_account", default=None)
TTL = 3600


def enabled():
    flag = os.getenv("KNIT_AUTH", "0")
    if flag not in ("0", "1"):
        raise ValueError("KNIT_AUTH может быть только 0 или 1")
    return flag == "1"


def email_address(value):
    email = value.strip().lower()
    if (len(email) > 254 or ".." in email or
            not re.fullmatch(r"[a-z0-9_+%-][a-z0-9._+%-]{0,63}@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email)):
        return ""
    return email


def password_ok(value):
    return 12 <= len(value) <= 256


def _hash(password, existing=None):
    salt = bytes.fromhex(existing.split(".")[0]) if existing else secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3,
                            maxmem=128 * 1024 * 1024, dklen=32)
    return salt.hex() + "." + digest.hex()


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True)
class Owner:
    subject: str
    path: Path
    book: str
    admin: bool
    budget_kopecks: int | None = None


def owner():
    """Recheck revocation even for callbacks on an already-open socket."""
    session = _session.get()
    if session:
        identity = session[0].lookup(session[1])
        if identity:
            return identity
    raise PermissionError("Требуется вход в Knit")


class Accounts:
    def __init__(self):
        if not enabled() or len(os.getenv("CHAINLIT_AUTH_SECRET", "").strip()) < 32:
            raise RuntimeError("Для KNIT_AUTH=1 нужен CHAINLIT_AUTH_SECRET длиной от 32 символов")
        budget.default()
        self.legacy = Path(os.getenv("KNIT_DB", "runs/knit.sqlite")).resolve()
        self.root = self.legacy.with_name(self.legacy.name + ".accounts")
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.demo = not os.getenv("KNIT_SMTP_HOST")
        self.inbox = {}
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts(
                    uid TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE,
                    book TEXT NOT NULL UNIQUE, legacy INTEGER DEFAULT 0,
                    password TEXT, confirmed INTEGER DEFAULT 0, admin INTEGER DEFAULT 0,
                    blocked INTEGER DEFAULT 0, revision INTEGER DEFAULT 0,
                    created TEXT DEFAULT CURRENT_TIMESTAMP, last_login TEXT);
                CREATE TABLE IF NOT EXISTS tickets(
                    digest TEXT PRIMARY KEY, uid TEXT, purpose TEXT, candidate TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS attempts(bucket TEXT, ts INTEGER);
                CREATE INDEX IF NOT EXISTS attempts_bucket ON attempts(bucket,ts);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "budget_kopecks" not in {r[1] for r in db.execute("PRAGMA table_info(accounts)")}:
                db.execute("ALTER TABLE accounts ADD COLUMN budget_kopecks INTEGER")
            if not db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                email = email_address(os.getenv("KNIT_ADMIN_EMAIL", ""))
                if not email:
                    raise RuntimeError("Для первого запуска нужен KNIT_ADMIN_EMAIL")
                db.execute("""INSERT INTO accounts(uid,email,book,legacy,admin)
                              VALUES(?,?,?,1,1)""",
                           (uuid4().hex, email, os.getenv("KNIT_BOOK", "default")))

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root / "accounts.sqlite", timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def path(self, row):
        return self.legacy if row["legacy"] else self.root / (row["uid"] + ".sqlite")

    def bootstrap(self, password):
        """One-time local console setup. No web request can claim the demo admin."""
        if (not self.demo and registration_open()) or not password_ok(password):
            return False
        with self.db() as db:
            return bool(db.execute("""UPDATE accounts SET confirmed=1,password=?
                WHERE legacy=1 AND confirmed=0 AND blocked=0""", (_hash(password),)).rowcount)

    def limit(self, address, email, action):
        now = int(time.time())
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM attempts WHERE ts<=?", (now - 900,))
            keys = [("ip:" + _digest(address), 60), (action + ":" + _digest(email), 8)]
            for key, maximum in keys:
                if db.execute("SELECT count(*) FROM attempts WHERE bucket=?", (key,)).fetchone()[0] >= maximum:
                    return False
            db.executemany("INSERT INTO attempts VALUES(?,?)", [(key, now) for key, _ in keys])
            return True

    def request(self, email, action, password=""):
        """Only the ticket recipient chooses which pending password to activate."""
        email = email_address(email)
        if not email or action not in ("register", "invite", "recover"):
            return
        if action == "register" and (not registration_open() or not password_ok(password)):
            return
        candidate = _hash(password) if action == "register" else None
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if action != "recover":
                uid = uuid4().hex
                db.execute("INSERT OR IGNORE INTO accounts(uid,email,book) VALUES(?,?,?)",
                           (uid, email, "nb-" + uid))
            row = db.execute("SELECT * FROM accounts WHERE email=? AND blocked=0", (email,)).fetchone()
            if not row or bool(row["confirmed"]) != (action == "recover"):
                return
            if self.demo and row["legacy"] and not row["confirmed"]:
                return
            token = secrets.token_urlsafe(32)
            digest = _digest(token)
            now = int(time.time())
            db.execute("DELETE FROM tickets WHERE expires<=?", (now,))
            db.execute("INSERT INTO tickets VALUES(?,?,?,?,?)",
                       (digest, row["uid"], action, candidate, now + TTL))
        return token

    def activate(self, token, password, *, purpose=None):
        if len(token) != 43 or not password_ok(password):
            return False
        key = _digest(token)
        with self.db() as db:
            row = db.execute("""SELECT * FROM tickets WHERE digest=? AND expires>?""",
                             (key, int(time.time()))).fetchone()
            if not row or (purpose and row["purpose"] != purpose):
                return False
            if row["purpose"] == "register" and not registration_open():
                return False
            hashed = _hash(password, row["candidate"])
            if row["candidate"] and not secrets.compare_digest(hashed, row["candidate"]):
                return False
            # Recheck under the write lock after the slow password calculation.
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("DELETE FROM tickets WHERE digest=? AND expires>?",
                              (key, int(time.time()))).rowcount:
                return False
            db.execute("DELETE FROM tickets WHERE uid=?", (row["uid"],))
            return bool(db.execute("""UPDATE accounts SET password=?,confirmed=1,revision=revision+1
                WHERE uid=? AND blocked=0""", (hashed, row["uid"])).rowcount)

    def login(self, email, password):
        with self.db() as db:
            row = db.execute("""SELECT uid,password,revision FROM accounts
                WHERE email=? AND confirmed=1 AND blocked=0""", (email_address(email),)).fetchone()
            expected = row["password"] if row else None
            actual = _hash(password[:256], expected)
            if not expected or not password_ok(password) or not secrets.compare_digest(actual, expected):
                return
            if db.execute("""UPDATE accounts SET last_login=CURRENT_TIMESTAMP
                    WHERE uid=? AND revision=? AND blocked=0""", (row["uid"], row["revision"])).rowcount:
                return f"{row['uid']}.{row['revision']}"

    def lookup(self, subject):
        uid, _, revision = subject.partition(".")
        with self.db() as db:
            row = db.execute("""SELECT * FROM accounts WHERE uid=? AND revision=?
                AND confirmed=1 AND blocked=0""", (uid, revision)).fetchone()
            if row:
                return Owner(subject, self.path(row), row["book"], bool(row["admin"]), row["budget_kopecks"])

    def logout(self, subject):
        with self.db() as db:
            db.execute("UPDATE accounts SET revision=revision+1 WHERE uid=? AND revision=?",
                       subject.split(".", 1))

    def change(self, subject, uid, action):
        actor = self.lookup(subject)
        if not actor or not actor.admin or uid == subject.partition(".")[0]:
            return False
        updates = {"block": "blocked=1", "unblock": "blocked=0", "promote": "admin=1"}
        if action not in updates:
            return False
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(f"""UPDATE accounts SET {updates[action]},revision=revision+1
                WHERE uid=? AND (?!='promote' OR (confirmed=1 AND blocked=0))""", (uid, action))
            if changed.rowcount:
                db.execute("DELETE FROM tickets WHERE uid=?", (uid,))
            return bool(changed.rowcount)

    def set_budget(self, subject, uid, amount):
        actor = self.lookup(subject)
        if not actor or not actor.admin:
            return False
        value = budget.parse(amount) if amount.strip() else None
        with self.db() as db:
            return bool(db.execute("UPDATE accounts SET budget_kopecks=? WHERE uid=?", (value, uid)).rowcount)

    def users(self):
        with self.db() as db:
            rows = db.execute("""SELECT email,uid,confirmed,blocked,admin,legacy,created,last_login,budget_kopecks
                               FROM accounts ORDER BY created,rowid""").fetchall()
        for row in rows:
            path = self.path(row)
            chats = cost = 0
            if path.exists():
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
                    if db.execute("PRAGMA table_info(chat_threads)").fetchone():
                        chats = db.execute("SELECT count(*) FROM chat_threads").fetchone()[0]
                    columns = {r[1] for r in db.execute("PRAGMA table_info(model_calls)")}
                    if "cost_rub" in columns or "cost" in columns:
                        column = "cost_rub" if "cost_rub" in columns else "cost"
                        cost = db.execute(f"SELECT coalesce(sum({column}),0) FROM model_calls").fetchone()[0]
            yield dict(row, chats=chats, cost=cost)

    def preview(self, token, link):
        """Demo outbox is in memory only. Neither secrets nor addresses reach logs."""
        if self.demo:
            self.inbox[_digest(token)] = link
            logging.getLogger(__name__).info("Knit · локальное письмо доступно на /admin")

    def links(self):
        with self.db() as db:
            rows = db.execute("""SELECT digest,email,purpose FROM tickets JOIN accounts USING(uid)
                                WHERE expires>?""", (int(time.time()),)).fetchall()
        valid = {row["digest"] for row in rows}
        for key in list(self.inbox):
            if key not in valid:
                self.inbox.pop(key, None)
        return [(r["email"], r["purpose"], self.inbox[r["digest"]]) for r in rows if r["digest"] in self.inbox]
