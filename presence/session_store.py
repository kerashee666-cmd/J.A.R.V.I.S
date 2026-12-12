"""Local SQLite presence history with DPAPI-protected biometric samples."""
from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Iterable


_EMBEDDING_SIZE = 128


class PresenceStoreError(RuntimeError):
    """Local presence data could not be read or safely updated."""


def _default_path() -> Path:
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        root = os.environ.get("XDG_DATA_HOME")
    if not root:
        root = str(Path.home() / ".local" / "share")
    return Path(root) / "Mark-LVIII" / "presence" / "presence.sqlite3"


def _valid_time(value: float, name: str) -> float:
    if (
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) or value < 0
    ):
        raise ValueError(f"{name} must be finite and non-negative")
    return float(value)


def _validate_embedding(value: object) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != _EMBEDDING_SIZE:
        raise PresenceStoreError("an embedding has an invalid shape")
    if any(
        isinstance(number, bool) or not isinstance(number, (int, float))
        or not math.isfinite(number)
        for number in value
    ):
        raise PresenceStoreError("an embedding contains an invalid number")
    return [float(number) for number in value]


class PresenceStore:
    """Thread-safe store; embeddings are encrypted before they enter SQLite."""

    def __init__(self, path: Path | str | None = None, protector=None):
        self.path = Path(path) if path is not None else _default_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._protector_impl = protector
        self._lock = threading.RLock()
        try:
            self._db = sqlite3.connect(
                self.path, timeout=5.0, isolation_level=None,
                check_same_thread=False,
            )
            self._db.row_factory = sqlite3.Row
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._create_schema()
        except (OSError, sqlite3.Error) as exc:
            raise PresenceStoreError(f"could not initialize local presence database: {exc}") from exc

    def _create_schema(self) -> None:
        with self._lock:
            self._db.executescript("""
                CREATE TABLE IF NOT EXISTS owner_embeddings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    modality TEXT NOT NULL CHECK (modality IN ('rgb', 'ir')),
                    embedding_blob BLOB NOT NULL,
                    quality_score REAL NOT NULL CHECK (quality_score >= 0 AND quality_score <= 1),
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS presence_sessions (
                    id TEXT PRIMARY KEY,
                    started_at REAL NOT NULL,
                    last_seen_at REAL NOT NULL,
                    state TEXT NOT NULL,
                    greeted INTEGER NOT NULL DEFAULT 0 CHECK (greeted IN (0, 1)),
                    ended_at REAL,
                    greeting_claimed_until REAL NOT NULL DEFAULT 0,
                    trigger_reason TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS greeting_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES presence_sessions(id),
                    greeting_text TEXT NOT NULL,
                    context_summary TEXT NOT NULL,
                    used_gemini INTEGER NOT NULL CHECK (used_gemini IN (0, 1)),
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS greeting_history_created_at
                    ON greeting_history(created_at DESC);
            """)

    def _get_protector(self):
        if self._protector_impl is not None:
            return self._protector_impl
        from core.presence import _CurrentUserProtector
        return _CurrentUserProtector

    def _protect(self, payload: bytes) -> bytes:
        try:
            return self._get_protector().protect(payload)
        except Exception as exc:
            raise PresenceStoreError(f"could not protect local embedding: {exc}") from exc

    def _unprotect(self, payload: bytes) -> bytes:
        try:
            return self._get_protector().unprotect(payload)
        except Exception as exc:
            raise PresenceStoreError(f"could not unlock local embedding: {exc}") from exc

    def replace_embeddings(
        self,
        embeddings: dict[str, Iterable[Iterable[float]]],
        *,
        quality_scores: dict[str, Iterable[float]] | None = None,
        created_at: float = 0.0,
    ) -> int:
        created_at = _valid_time(created_at, "created_at")
        if not isinstance(embeddings, dict) or set(embeddings) - {"rgb", "ir"}:
            raise ValueError("embeddings must map RGB/IR modalities to samples")
        quality_scores = quality_scores or {}
        records: list[tuple[str, bytes, float, float]] = []
        for modality, samples in embeddings.items():
            if modality not in ("rgb", "ir"):
                raise ValueError("unsupported embedding modality")
            sample_list = list(samples)
            scores = list(quality_scores.get(modality, ()))
            if scores and len(scores) != len(sample_list):
                raise ValueError("quality scores must align with embedding samples")
            for index, sample in enumerate(sample_list):
                vector = _validate_embedding(sample)
                score = scores[index] if scores else 1.0
                if (
                    isinstance(score, bool) or not isinstance(score, (int, float))
                    or not math.isfinite(score) or not 0 <= score <= 1
                ):
                    raise ValueError("quality score must be between zero and one")
                payload = json.dumps(
                    vector, allow_nan=False, separators=(",", ":")
                ).encode("utf-8")
                records.append((modality, self._protect(payload), float(score), created_at))
        if not records:
            raise ValueError("at least one valid embedding is required")
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._db.execute("DELETE FROM owner_embeddings")
                self._db.executemany(
                    """INSERT INTO owner_embeddings
                       (modality, embedding_blob, quality_score, created_at)
                       VALUES (?, ?, ?, ?)""",
                    records,
                )
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return len(records)

    def load_embeddings(self, modality: str | None = None) -> dict[str, list[list[float]]]:
        if modality is not None and modality not in ("rgb", "ir"):
            raise ValueError("unsupported embedding modality")
        with self._lock:
            query = "SELECT modality, embedding_blob FROM owner_embeddings"
            args: tuple = ()
            if modality:
                query += " WHERE modality = ?"
                args = (modality,)
            query += " ORDER BY id"
            rows = self._db.execute(query, args).fetchall()
        result: dict[str, list[list[float]]] = {"rgb": [], "ir": []}
        for row in rows:
            try:
                decoded = json.loads(self._unprotect(row["embedding_blob"]).decode("utf-8"))
                result[row["modality"]].append(_validate_embedding(decoded))
            except PresenceStoreError:
                raise
            except Exception as exc:
                raise PresenceStoreError(f"stored embedding is malformed: {exc}") from exc
        return {key: value for key, value in result.items() if value}

    def has_embeddings(self) -> bool:
        with self._lock:
            return self._db.execute(
                "SELECT 1 FROM owner_embeddings LIMIT 1"
            ).fetchone() is not None

    def delete_embeddings(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM owner_embeddings")

    def migrate_legacy_templates(self, legacy_store, *, created_at: float = 0.0) -> int:
        """Idempotently import encrypted-file templates, leaving the source intact."""
        created_at = _valid_time(created_at, "created_at")
        if not legacy_store.enrolled():
            return 0
        templates = legacy_store.load()
        if not isinstance(templates, dict) or set(templates) - {"rgb", "ir"}:
            raise PresenceStoreError("legacy enrollment has an invalid shape")
        prepared: list[tuple[str, bytes, float, float]] = []
        for modality, samples in templates.items():
            if not isinstance(samples, list):
                raise PresenceStoreError("legacy enrollment samples are malformed")
            for sample in samples:
                vector = _validate_embedding(sample)
                blob = self._protect(json.dumps(
                    vector, allow_nan=False, separators=(",", ":")
                ).encode("utf-8"))
                prepared.append((modality, blob, 1.0, created_at))
        if not prepared:
            raise PresenceStoreError("legacy enrollment contained no samples")

        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                if self._db.execute(
                    "SELECT 1 FROM owner_embeddings LIMIT 1"
                ).fetchone():
                    self._db.execute("ROLLBACK")
                    return 0
                self._db.executemany(
                    """INSERT INTO owner_embeddings
                       (modality, embedding_blob, quality_score, created_at)
                       VALUES (?, ?, ?, ?)""",
                    prepared,
                )
                rows = self._db.execute(
                    "SELECT modality, embedding_blob FROM owner_embeddings ORDER BY id"
                ).fetchall()
                verified = {"rgb": [], "ir": []}
                for row in rows:
                    decoded = json.loads(
                        self._unprotect(row["embedding_blob"]).decode("utf-8")
                    )
                    verified[row["modality"]].append(_validate_embedding(decoded))
                verified = {
                    key: value for key, value in verified.items() if value
                }
                expected = {
                    key: [_validate_embedding(item) for item in value]
                    for key, value in templates.items()
                    if value
                }
                if verified != expected:
                    raise PresenceStoreError("legacy enrollment verification failed")
                self._db.execute("COMMIT")
            except Exception as exc:
                self._db.execute("ROLLBACK")
                if isinstance(exc, PresenceStoreError):
                    raise
                raise PresenceStoreError(f"legacy enrollment import failed: {exc}") from exc
        return len(prepared)

    def create_session(self, *, now: float, state: str, trigger_reason: str = "") -> str:
        now = _valid_time(now, "now")
        if not isinstance(state, str) or not state.strip():
            raise ValueError("session state must be non-empty text")
        session_id = str(uuid.uuid4())
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "UPDATE presence_sessions SET ended_at = ? WHERE ended_at IS NULL",
                    (now,),
                )
                self._db.execute(
                    """INSERT INTO presence_sessions
                       (id, started_at, last_seen_at, state, trigger_reason)
                       VALUES (?, ?, ?, ?, ?)""",
                    (session_id, now, now, state, str(trigger_reason)[:120]),
                )
                self._db.execute("COMMIT")
            except Exception:
                self._db.execute("ROLLBACK")
                raise
        return session_id

    def heartbeat(self, session_id: str, *, now: float, state: str) -> bool:
        now = _valid_time(now, "now")
        if not isinstance(state, str) or not state.strip():
            raise ValueError("session state must be non-empty text")
        with self._lock:
            result = self._db.execute(
                """UPDATE presence_sessions SET last_seen_at = ?, state = ?
                   WHERE id = ? AND ended_at IS NULL AND last_seen_at <= ?""",
                (now, state, session_id, now),
            )
            return result.rowcount == 1

    def set_session_state(self, session_id: str, *, state: str) -> bool:
        if not isinstance(state, str) or not state.strip():
            raise ValueError("session state must be non-empty text")
        with self._lock:
            result = self._db.execute(
                """UPDATE presence_sessions SET state = ?
                   WHERE id = ? AND ended_at IS NULL""",
                (state, session_id),
            )
            return result.rowcount == 1

    def close_session(self, session_id: str, *, ended_at: float) -> bool:
        ended_at = _valid_time(ended_at, "ended_at")
        with self._lock:
            result = self._db.execute(
                """UPDATE presence_sessions SET ended_at = ?, state = 'OWNER_ABSENT'
                   WHERE id = ? AND ended_at IS NULL AND started_at <= ?""",
                (ended_at, session_id, ended_at),
            )
            return result.rowcount == 1

    def latest_session(self) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM presence_sessions ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
        return dict(row) if row is not None else None

    def get_session(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM presence_sessions WHERE id = ?", (session_id,)
            ).fetchone()
        return dict(row) if row is not None else None

    def claim_greeting(
        self, session_id: str, *, now: float, cooldown_seconds: float,
        claim_seconds: float = 30.0,
    ) -> bool:
        now = _valid_time(now, "now")
        cooldown_seconds = _valid_time(cooldown_seconds, "cooldown_seconds")
        claim_seconds = _valid_time(claim_seconds, "claim_seconds")
        if claim_seconds == 0:
            raise ValueError("claim_seconds must be positive")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                last = self._db.execute(
                    "SELECT MAX(created_at) AS latest FROM greeting_history"
                ).fetchone()["latest"]
                if last is not None and now - last < cooldown_seconds:
                    self._db.execute("ROLLBACK")
                    return False
                result = self._db.execute(
                    """UPDATE presence_sessions SET greeting_claimed_until = ?
                       WHERE id = ? AND ended_at IS NULL AND greeted = 0
                       AND greeting_claimed_until <= ?""",
                    (now + claim_seconds, session_id, now),
                )
                self._db.execute("COMMIT")
                return result.rowcount == 1
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def record_greeting(
        self,
        session_id: str,
        greeting_text: str,
        context_summary: str,
        *,
        used_gemini: bool,
        now: float,
    ) -> bool:
        now = _valid_time(now, "now")
        if type(used_gemini) is not bool:
            raise ValueError("used_gemini must be a boolean")
        greeting_text = str(greeting_text or "").strip()
        context_summary = str(context_summary or "").strip()
        if not greeting_text:
            raise ValueError("greeting text must not be empty")
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                result = self._db.execute(
                    """UPDATE presence_sessions SET greeted = 1, greeting_claimed_until = 0
                       WHERE id = ? AND ended_at IS NULL AND greeted = 0
                       AND greeting_claimed_until >= ?""",
                    (session_id, now),
                )
                if result.rowcount != 1:
                    self._db.execute("ROLLBACK")
                    return False
                self._db.execute(
                    """INSERT INTO greeting_history
                       (session_id, greeting_text, context_summary, used_gemini, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (session_id, greeting_text[:240], context_summary[:2000],
                     int(used_gemini), now),
                )
                self._db.execute("COMMIT")
                return True
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def release_greeting_claim(self, session_id: str) -> None:
        with self._lock:
            self._db.execute(
                """UPDATE presence_sessions SET greeting_claimed_until = 0
                   WHERE id = ? AND greeted = 0""",
                (session_id,),
            )

    def recent_greetings(self, limit: int = 5) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("greeting limit must be between 1 and 20")
        with self._lock:
            rows = self._db.execute(
                """SELECT greeting_text, context_summary, used_gemini, created_at,
                          session_id
                   FROM greeting_history ORDER BY created_at DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [
            {**dict(row), "used_gemini": bool(row["used_gemini"])}
            for row in rows
        ]

    def import_legacy_greeting(self, timestamp: float, text: str) -> bool:
        timestamp = _valid_time(timestamp, "timestamp")
        clean_text = str(text or "").strip()[:240]
        if not clean_text:
            return False
        legacy_session_id = "legacy-" + uuid.uuid4().hex
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if self._db.execute(
                    "SELECT 1 FROM greeting_history LIMIT 1"
                ).fetchone():
                    self._db.execute("ROLLBACK")
                    return False
                self._db.execute(
                    """INSERT INTO presence_sessions
                       (id, started_at, last_seen_at, state, greeted, ended_at,
                        trigger_reason)
                       VALUES (?, ?, ?, 'OWNER_ABSENT', 1, ?, 'legacy_greeting')""",
                    (legacy_session_id, timestamp, timestamp, timestamp),
                )
                self._db.execute(
                    """INSERT INTO greeting_history
                       (session_id, greeting_text, context_summary, used_gemini, created_at)
                       VALUES (?, ?, 'Imported prior cooldown record', 1, ?)""",
                    (legacy_session_id, clean_text, timestamp),
                )
                self._db.execute("COMMIT")
                return True
            except Exception:
                self._db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._db.close()


class SqliteTemplateStore:
    """Compatibility adapter for the existing PresenceService store contract."""

    def __init__(self, database: PresenceStore, legacy_store=None):
        self.database = database
        self.legacy_store = legacy_store
        self._migration_lock = threading.Lock()
        self._migration_checked = False

    def _ensure_migrated(self) -> None:
        if self._migration_checked:
            return
        with self._migration_lock:
            if self._migration_checked:
                return
            if (
                self.legacy_store is not None
                and self.legacy_store.enrolled()
                and not self.database.has_embeddings()
            ):
                self.database.migrate_legacy_templates(
                    self.legacy_store, created_at=time.time(),
                )
            self._migration_checked = True

    def enrolled(self) -> bool:
        self._ensure_migrated()
        return self.database.has_embeddings()

    def load(self) -> dict[str, list[list[float]]]:
        self._ensure_migrated()
        return self.database.load_embeddings()

    def save(self, templates: dict[str, list[list[float]]]) -> None:
        self._ensure_migrated()
        self.database.replace_embeddings(templates, created_at=time.time())

    def delete(self) -> None:
        self.database.delete_embeddings()
        if self.legacy_store is not None:
            self.legacy_store.delete()
        self._migration_checked = True
