"""Transactional append-only room event log and immutable snapshots."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any

from hermano_agents.clock import require_utc
from hermano_agents.wire import (
    ROOM_EVENT_WIRE_VERSION,
    WireContract,
    validate_wire_document,
)

LATEST_DATABASE_VERSION = 4


class IdempotencyConflict(RuntimeError):
    """An idempotency key was reused for a different logical operation."""


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _thaw(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw(item) for item in value]
    return value


@dataclass(frozen=True)
class RoomEvent:
    """One committed causal transition in a room."""

    event_id: str
    room_id: str
    seq: int
    kind: str
    aggregate_id: str
    occurred_at: datetime
    payload: Mapping[str, Any]
    policy_version: str
    consent_version: str
    idempotency_key: str

    def as_dict(self) -> dict[str, Any]:
        document = {
            "schema_version": ROOM_EVENT_WIRE_VERSION,
            "event_id": self.event_id,
            "room_id": self.room_id,
            "seq": self.seq,
            "kind": self.kind,
            "aggregate_id": self.aggregate_id,
            "occurred_at": self.occurred_at.isoformat(),
            "payload": _thaw(self.payload),
            "policy_version": self.policy_version,
            "consent_version": self.consent_version,
            "idempotency_key": self.idempotency_key,
        }
        validate_wire_document(document, WireContract.ROOM_EVENT_V1)
        return document


@dataclass(frozen=True)
class RoomSnapshot:
    """A causally ordered, immutable room-log view."""

    room_id: str
    seq: int
    events: tuple[RoomEvent, ...]
    content_hash: str


class SQLiteRoomEventLog:
    """SQLite-backed log with per-room sequencing and retry-safe appends."""

    def __init__(self, database: str | Path = ":memory:") -> None:
        self._connection = sqlite3.connect(str(database), isolation_level=None)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._migrate_schema()

    def _migrate_schema(self) -> None:
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version INTEGER PRIMARY KEY CHECK (version > 0),
                    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            applied = {
                int(row["version"])
                for row in self._connection.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                ).fetchall()
            }
            if applied and max(applied) > LATEST_DATABASE_VERSION:
                raise RuntimeError("database schema is newer than this application")
            for version in range(1, LATEST_DATABASE_VERSION + 1):
                if version in applied:
                    continue
                self._apply_migration(version)
                self._connection.execute(
                    "INSERT INTO schema_migrations (version) VALUES (?)",
                    (version,),
                )
            self._connection.execute("COMMIT")
        except BaseException:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise

    def _apply_migration(self, version: int) -> None:
        if version == 1:
            self._create_room_events_table()
            return
        if version == 2:
            columns = {
                row["name"]
                for row in self._connection.execute("PRAGMA table_info(room_events)").fetchall()
            }
            if "wire_schema_version" not in columns:
                self._connection.execute(
                    """
                    ALTER TABLE room_events
                    ADD COLUMN wire_schema_version TEXT NOT NULL
                    DEFAULT 'hermano.room-event.v1'
                    """
                )
            return
        if version == 3:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS policy_records (
                    record_id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL,
                    seq INTEGER NOT NULL CHECK (seq > 0),
                    kind TEXT NOT NULL,
                    subject_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    UNIQUE (room_id, idempotency_key),
                    UNIQUE (room_id, seq)
                )
                """
            )
            self._connection.execute(
                """
                CREATE INDEX IF NOT EXISTS policy_records_subject
                ON policy_records (room_id, subject_id, seq)
                """
            )
            return
        if version == 4:
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS data_assets (
                    asset_id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    category TEXT NOT NULL,
                    storage_ref TEXT NOT NULL,
                    subject_ids_json TEXT NOT NULL,
                    content_hash TEXT NOT NULL,
                    registered_at TEXT NOT NULL,
                    retention_until TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    UNIQUE (room_id, idempotency_key)
                )
                """
            )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS data_lineage (
                    room_id TEXT NOT NULL,
                    source_asset_id TEXT NOT NULL,
                    derived_asset_id TEXT NOT NULL,
                    PRIMARY KEY (room_id, source_asset_id, derived_asset_id),
                    FOREIGN KEY (source_asset_id) REFERENCES data_assets(asset_id),
                    FOREIGN KEY (derived_asset_id) REFERENCES data_assets(asset_id)
                )
                """
            )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS deletion_records (
                    record_id TEXT PRIMARY KEY,
                    room_id TEXT NOT NULL,
                    seq INTEGER NOT NULL CHECK (seq > 0),
                    asset_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    proof_ref TEXT,
                    occurred_at TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    UNIQUE (room_id, seq),
                    UNIQUE (room_id, idempotency_key),
                    FOREIGN KEY (asset_id) REFERENCES data_assets(asset_id)
                )
                """
            )
            self._connection.execute(
                """
                CREATE INDEX IF NOT EXISTS deletion_records_asset
                ON deletion_records (room_id, asset_id, seq)
                """
            )
            return
        raise RuntimeError(f"unknown database migration {version}")

    def _create_room_events_table(self) -> None:
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS room_events (
                room_id TEXT NOT NULL,
                seq INTEGER NOT NULL CHECK (seq > 0),
                event_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                aggregate_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                consent_version TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                PRIMARY KEY (room_id, seq),
                UNIQUE (event_id),
                UNIQUE (room_id, idempotency_key)
            )
            """
        )
        self._connection.execute(
            """
            CREATE INDEX IF NOT EXISTS room_events_aggregate
            ON room_events (room_id, aggregate_id, seq)
            """
        )

    @property
    def database_version(self) -> int:
        row = self._connection.execute(
            "SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations"
        ).fetchone()
        return int(row["version"])

    @property
    def applied_migrations(self) -> tuple[int, ...]:
        return tuple(
            int(row["version"])
            for row in self._connection.execute(
                "SELECT version FROM schema_migrations ORDER BY version"
            ).fetchall()
        )

    def close(self) -> None:
        self._connection.close()

    def __enter__(self) -> SQLiteRoomEventLog:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def append(
        self,
        *,
        event_id: str,
        room_id: str,
        kind: str,
        aggregate_id: str,
        occurred_at: datetime,
        payload: Mapping[str, Any],
        policy_version: str,
        consent_version: str,
        idempotency_key: str,
    ) -> RoomEvent:
        """Atomically append an event, or return its identical prior append."""
        required_strings = {
            "event_id": event_id,
            "room_id": room_id,
            "kind": kind,
            "aggregate_id": aggregate_id,
            "policy_version": policy_version,
            "consent_version": consent_version,
            "idempotency_key": idempotency_key,
        }
        for field_name, value in required_strings.items():
            if not value.strip():
                raise ValueError(f"{field_name} must not be blank")
        require_utc(occurred_at, "occurred_at")
        payload_json = _canonical_json(dict(payload))

        self._connection.execute("BEGIN IMMEDIATE")
        try:
            prior = self._connection.execute(
                """
                SELECT * FROM room_events
                WHERE room_id = ? AND idempotency_key = ?
                """,
                (room_id, idempotency_key),
            ).fetchone()
            if prior is not None:
                if not self._matches(
                    prior,
                    event_id=event_id,
                    kind=kind,
                    aggregate_id=aggregate_id,
                    payload_json=payload_json,
                    policy_version=policy_version,
                    consent_version=consent_version,
                ):
                    raise IdempotencyConflict(
                        f"idempotency key {idempotency_key!r} was reused in room {room_id!r}"
                    )
                self._connection.execute("COMMIT")
                return self._from_row(prior)

            row = self._connection.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM room_events WHERE room_id = ?",
                (room_id,),
            ).fetchone()
            seq = int(row["next_seq"])
            self._connection.execute(
                """
                INSERT INTO room_events (
                    room_id, seq, event_id, kind, aggregate_id, occurred_at,
                    payload_json, policy_version, consent_version, idempotency_key,
                    wire_schema_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    room_id,
                    seq,
                    event_id,
                    kind,
                    aggregate_id,
                    occurred_at.isoformat(),
                    payload_json,
                    policy_version,
                    consent_version,
                    idempotency_key,
                    ROOM_EVENT_WIRE_VERSION,
                ),
            )
            self._connection.execute("COMMIT")
        except BaseException:
            if self._connection.in_transaction:
                self._connection.execute("ROLLBACK")
            raise

        return RoomEvent(
            event_id=event_id,
            room_id=room_id,
            seq=seq,
            kind=kind,
            aggregate_id=aggregate_id,
            occurred_at=occurred_at,
            payload=_freeze(json.loads(payload_json)),
            policy_version=policy_version,
            consent_version=consent_version,
            idempotency_key=idempotency_key,
        )

    def get_by_idempotency_key(self, room_id: str, idempotency_key: str) -> RoomEvent | None:
        row = self._connection.execute(
            """
            SELECT * FROM room_events
            WHERE room_id = ? AND idempotency_key = ?
            """,
            (room_id, idempotency_key),
        ).fetchone()
        return None if row is None else self._from_row(row)

    def events(
        self,
        room_id: str,
        *,
        through_seq: int | None = None,
        aggregate_id: str | None = None,
    ) -> tuple[RoomEvent, ...]:
        clauses = ["room_id = ?"]
        parameters: list[object] = [room_id]
        if through_seq is not None:
            if through_seq < 0:
                raise ValueError("through_seq must be non-negative")
            clauses.append("seq <= ?")
            parameters.append(through_seq)
        if aggregate_id is not None:
            clauses.append("aggregate_id = ?")
            parameters.append(aggregate_id)
        rows = self._connection.execute(
            f"SELECT * FROM room_events WHERE {' AND '.join(clauses)} ORDER BY seq",  # noqa: S608
            parameters,
        ).fetchall()
        return tuple(self._from_row(row) for row in rows)

    def snapshot(self, room_id: str, *, through_seq: int | None = None) -> RoomSnapshot:
        events = self.events(room_id, through_seq=through_seq)
        seq = events[-1].seq if events else 0
        serialized = _canonical_json([_hashable_event_dict(event) for event in events]).encode()
        digest = hashlib.sha256(serialized).hexdigest()
        return RoomSnapshot(
            room_id=room_id,
            seq=seq,
            events=events,
            content_hash=f"sha256:{digest}",
        )

    @staticmethod
    def _matches(
        row: sqlite3.Row,
        *,
        event_id: str,
        kind: str,
        aggregate_id: str,
        payload_json: str,
        policy_version: str,
        consent_version: str,
    ) -> bool:
        return all(
            (
                row["event_id"] == event_id,
                row["kind"] == kind,
                row["aggregate_id"] == aggregate_id,
                row["payload_json"] == payload_json,
                row["policy_version"] == policy_version,
                row["consent_version"] == consent_version,
                row["wire_schema_version"] == ROOM_EVENT_WIRE_VERSION,
            )
        )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> RoomEvent:
        if row["wire_schema_version"] != ROOM_EVENT_WIRE_VERSION:
            raise RuntimeError(
                f"unsupported stored event wire version {row['wire_schema_version']!r}"
            )
        return RoomEvent(
            event_id=row["event_id"],
            room_id=row["room_id"],
            seq=row["seq"],
            kind=row["kind"],
            aggregate_id=row["aggregate_id"],
            occurred_at=datetime.fromisoformat(row["occurred_at"]),
            payload=_freeze(json.loads(row["payload_json"])),
            policy_version=row["policy_version"],
            consent_version=row["consent_version"],
            idempotency_key=row["idempotency_key"],
        )


def hash_events(events: Iterable[RoomEvent]) -> str:
    """Return the stable content hash used by a frozen authorship context."""
    serialized = _canonical_json([_hashable_event_dict(event) for event in events]).encode()
    return f"sha256:{hashlib.sha256(serialized).hexdigest()}"


def _hashable_event_dict(event: RoomEvent) -> dict[str, Any]:
    document = event.as_dict()
    document.pop("schema_version")
    return document
