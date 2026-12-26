"""Base applicative : comptes, documents, validations en attente, liaisons Telegram et journal."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from maintidoc.security.auth import hash_password, verify_password
from maintidoc.security.rbac import Classification, Role

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL, name TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, classification TEXT NOT NULL, path TEXT NOT NULL,
    sha256 TEXT NOT NULL, pages INTEGER, passages INTEGER, figures INTEGER, ocr_pages INTEGER,
    source TEXT, licence TEXT, version INTEGER NOT NULL DEFAULT 1, indexed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, requester TEXT NOT NULL, draft TEXT NOT NULL,
    priority TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, decided_at TEXT,
    decided_by TEXT, comment TEXT, ticket_id TEXT, checkpoint_id TEXT
);
CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, username TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_links (
    chat_id TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES users(username), linked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_codes (code TEXT PRIMARY KEY, username TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
    outcome TEXT NOT NULL, detail TEXT NOT NULL, previous TEXT NOT NULL, digest TEXT NOT NULL
);
"""


def now() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime | None = None) -> str:
    return (moment or now()).isoformat(timespec="seconds")


def fingerprint(text: str) -> str:
    """Empreinte d'une question : permet de corréler sans conserver le contenu."""
    return hashlib.sha256(text.encode()).hexdigest()[:12]


class AppStore:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA journal_mode = WAL")
        try:
            yield db
        finally:
            db.close()

    def _all(self, sql: str, *params: Any) -> list[dict[str, Any]]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, params).fetchall()]

    def _one(self, sql: str, *params: Any) -> dict[str, Any] | None:
        with self.connect() as db:
            row = db.execute(sql, params).fetchone()
        return dict(row) if row else None

    def _run(self, sql: str, *params: Any) -> int:
        with self.connect() as db:
            return db.execute(sql, params).rowcount

    # --- Comptes ----------------------------------------------------------------
    def add_user(self, username: str, password: str, role: str, name: str) -> None:
        self._run(
            """INSERT INTO users (username, password, role, name, created_at) VALUES (?,?,?,?,?)
               ON CONFLICT(username) DO UPDATE SET password=excluded.password, role=excluded.role, name=excluded.name""",
            username.strip().lower(), hash_password(password), Role(role).value, name, stamp(),
        )  # fmt: skip

    def user(self, username: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT username, role, name, active, created_at FROM users WHERE username = ?", username.lower()
        )

    def users(self) -> list[dict[str, Any]]:
        return self._all("SELECT username, role, name, active, created_at FROM users ORDER BY username")

    def set_user_state(self, username: str, *, role: str | None = None, active: bool | None = None) -> bool:
        changed = 0
        if role is not None:
            changed += self._run("UPDATE users SET role = ? WHERE username = ?", Role(role).value, username)
        if active is not None:
            changed += self._run("UPDATE users SET active = ? WHERE username = ?", int(active), username)
        return bool(changed)

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM users WHERE username = ? AND active = 1", username.strip().lower())
        if not verify_password(password, row["password"] if row else None):
            return None
        return self.user(row["username"])

    # --- Documents --------------------------------------------------------------
    def save_document(self, **doc: Any) -> None:
        fields = ("id", "title", "classification", "path", "sha256", "pages", "passages", "figures", "ocr_pages",
                  "source", "licence")  # fmt: skip
        doc["classification"] = Classification(doc["classification"]).value
        updates = ", ".join(f"{f}=excluded.{f}" for f in (*fields[1:], "indexed_at"))
        self._run(
            f"""INSERT INTO documents ({", ".join(fields)}, indexed_at) VALUES ({",".join("?" * 12)})
                ON CONFLICT(id) DO UPDATE SET {updates}, version = documents.version + 1""",
            *(doc[f] for f in fields), stamp(),
        )  # fmt: skip

    def document(self, doc_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM documents WHERE id = ?", doc_id)

    def documents(self, classifications: list[str]) -> list[dict[str, Any]]:
        marks = ",".join("?" * len(classifications))
        return self._all(
            f"SELECT * FROM documents WHERE classification IN ({marks}) ORDER BY title", *classifications
        )

    def set_classification(self, doc_id: str, classification: str) -> None:
        value = Classification(classification).value
        self._run("UPDATE documents SET classification = ? WHERE id = ?", value, doc_id)

    def delete_document(self, doc_id: str) -> None:
        self._run("DELETE FROM documents WHERE id = ?", doc_id)

    # --- Conversations ------------------------------------------------------------
    def claim_thread(self, thread_id: str, username: str) -> bool:
        """Rattache une conversation à son auteur ; personne d'autre ne peut la reprendre."""
        self._run("INSERT OR IGNORE INTO threads VALUES (?,?,?)", thread_id, username, stamp())
        owner = self._one("SELECT username FROM threads WHERE id = ?", thread_id)
        return owner["username"] == username

    # --- Validations humaines -----------------------------------------------------
    def add_approval(self, thread_id: str, requester: str, draft: dict[str, Any], checkpoint_id: str = "") -> str:
        """Le point de sauvegarde permet de reprendre CE brouillon, même si la conversation a continué."""
        approval_id = draft["idempotency_key"]
        self._run(
            """INSERT INTO approvals (id, thread_id, requester, draft, priority, status, created_at, checkpoint_id)
               VALUES (?,?,?,?,?,'en_attente',?,?)
               ON CONFLICT(id) DO UPDATE SET checkpoint_id = excluded.checkpoint_id""",
            approval_id, thread_id, requester, json.dumps(draft, ensure_ascii=False), draft["priority"], stamp(),
            checkpoint_id,
        )  # fmt: skip
        return approval_id

    def approval(self, approval_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM approvals WHERE id = ?", approval_id)
        return {**row, "draft": json.loads(row["draft"])} if row else None

    def approvals(self, username: str | None = None, pending: bool = True) -> list[dict[str, Any]]:
        where, params = ["1 = 1"], []
        if username:
            where.append("requester = ?")
            params.append(username)
        if pending:
            where.append("status = 'en_attente'")
        rows = self._all(
            f"SELECT * FROM approvals WHERE {' AND '.join(where)} ORDER BY created_at DESC LIMIT 100", *params
        )
        return [{**r, "draft": json.loads(r["draft"])} for r in rows]

    def take_approval(self, approval_id: str, decided_by: str, status: str, comment: str = "") -> bool:
        """Transition atomique : une seule décision est acceptée par brouillon."""
        return bool(
            self._run(
                """UPDATE approvals SET status = ?, decided_by = ?, decided_at = ?, comment = ?
                   WHERE id = ? AND status = 'en_attente'""",
                status, decided_by, stamp(), comment[:500], approval_id,
            )
        )  # fmt: skip

    def reopen_approval(self, approval_id: str) -> None:
        self._run(
            "UPDATE approvals SET status = 'en_attente', decided_by = NULL, decided_at = NULL WHERE id = ?",
            approval_id,
        )

    def finish_approval(self, approval_id: str, draft: dict[str, Any], ticket_id: str | None) -> None:
        self._run(
            "UPDATE approvals SET draft = ?, priority = ?, ticket_id = ? WHERE id = ?",
            json.dumps(draft, ensure_ascii=False), draft["priority"], ticket_id, approval_id,
        )  # fmt: skip

    # --- Telegram -----------------------------------------------------------------
    def telegram_code(self, username: str) -> str:
        code = f"{secrets.randbelow(10**8):08d}"
        self._run("DELETE FROM telegram_codes WHERE username = ? OR expires_at < ?", username, stamp())
        self._run("INSERT INTO telegram_codes VALUES (?,?,?)", code, username, stamp(now() + timedelta(minutes=10)))
        return code

    def link_telegram(self, chat_id: str, code: str) -> str | None:
        with self.connect() as db:
            row = db.execute(
                "DELETE FROM telegram_codes WHERE code = ? AND expires_at >= ? RETURNING username", (code, stamp())
            ).fetchone()
            if row is None:
                return None
            db.execute("INSERT OR REPLACE INTO telegram_links VALUES (?,?,?)", (chat_id, row["username"], stamp()))
            return row["username"]

    def unlink_telegram(self, chat_id: str) -> bool:
        return bool(self._run("DELETE FROM telegram_links WHERE chat_id = ?", chat_id))

    def telegram_user(self, chat_id: str) -> dict[str, Any] | None:
        return self._one(
            """SELECT u.username, u.role, u.name FROM telegram_links t JOIN users u USING (username)
               WHERE t.chat_id = ? AND u.active = 1""",
            chat_id,
        )

    # --- Journal --------------------------------------------------------------------
    def log(self, actor: str, action: str, outcome: str = "ok", **detail: Any) -> None:
        """Journal minimal et chaîné : ni question ni réponse, et toute altération se voit."""
        at, body = stamp(), json.dumps(detail, ensure_ascii=False, sort_keys=True, default=str)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT digest FROM audit ORDER BY id DESC LIMIT 1").fetchone()
            previous = last["digest"] if last else ""
            digest = hashlib.sha256("|".join([previous, at, actor, action, outcome, body]).encode()).hexdigest()
            db.execute(
                "INSERT INTO audit (at, actor, action, outcome, detail, previous, digest) VALUES (?,?,?,?,?,?,?)",
                (at, actor, action, outcome, body, previous, digest),
            )
            db.execute("COMMIT")

    def audit(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._all("SELECT id, at, actor, action, outcome, detail FROM audit ORDER BY id DESC LIMIT ?", limit)
        return [{**r, "detail": json.loads(r["detail"])} for r in rows]

    def audit_is_intact(self) -> bool:
        previous = ""
        for r in self._all("SELECT * FROM audit ORDER BY id"):
            body = "|".join([previous, r["at"], r["actor"], r["action"], r["outcome"], r["detail"]])
            if r["previous"] != previous or r["digest"] != hashlib.sha256(body.encode()).hexdigest():
                return False
            previous = r["digest"]
        return True
