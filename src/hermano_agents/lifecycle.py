"""Retention deadlines, data lineage, and auditable deletion orchestration."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from hermano_agents.clock import Clock, require_utc
from hermano_agents.event_log import IdempotencyConflict, SQLiteRoomEventLog


class InvalidLifecycleTransition(RuntimeError):
    """A data asset or deletion transition violates lifecycle ordering."""


@dataclass(frozen=True)
class DataAsset:
    asset_id: str
    room_id: str
    policy_version: str
    category: str
    storage_ref: str
    subject_ids: tuple[str, ...]
    content_hash: str
    registered_at: datetime
    retention_until: datetime
    source_asset_ids: tuple[str, ...]
    deletion_requested_at: datetime | None
    deleted_at: datetime | None
    deletion_proof_ref: str | None

    @property
    def active(self) -> bool:
        return self.deleted_at is None


class DataLifecycleRegistry:
    """Keeps raw storage out of the log while tracking its lifecycle evidence."""

    def __init__(self, event_log: SQLiteRoomEventLog, clock: Clock) -> None:
        self._event_log = event_log
        self._clock = clock

    def register_asset(
        self,
        room_id: str,
        *,
        asset_id: str,
        policy_version: str,
        category: str,
        storage_ref: str,
        subject_ids: Iterable[str],
        content_hash: str,
        retention_until: datetime,
        source_asset_ids: Iterable[str] = (),
        idempotency_key: str,
    ) -> DataAsset:
        require_utc(retention_until, "retention_until")
        if retention_until <= self._clock.now():
            raise ValueError("retention_until must be in the future at registration")
        subjects = tuple(subject_ids)
        if any(not subject.strip() for subject in subjects):
            raise ValueError("subject_ids cannot contain blank values")
        if len(set(subjects)) != len(subjects):
            raise ValueError("subject_ids must be unique")
        sources = tuple(source_asset_ids)
        if len(set(sources)) != len(sources):
            raise ValueError("source_asset_ids must be unique")
        for name, value in {
            "room_id": room_id,
            "asset_id": asset_id,
            "policy_version": policy_version,
            "category": category,
            "storage_ref": storage_ref,
            "content_hash": content_hash,
            "idempotency_key": idempotency_key,
        }.items():
            if not value.strip():
                raise ValueError(f"{name} must not be blank")
        command = {
            "asset_id": asset_id,
            "policy_version": policy_version,
            "category": category,
            "storage_ref": storage_ref,
            "subject_ids_json": _canonical_json(list(subjects)),
            "content_hash": content_hash,
            "retention_until": retention_until.isoformat(),
            "source_asset_ids": sources,
        }
        connection = self._event_log._connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            prior = connection.execute(
                """
                SELECT * FROM data_assets
                WHERE room_id = ? AND idempotency_key = ?
                """,
                (room_id, idempotency_key),
            ).fetchone()
            if prior is not None:
                prior_sources = tuple(
                    row["source_asset_id"]
                    for row in connection.execute(
                        """
                        SELECT source_asset_id FROM data_lineage
                        WHERE room_id = ? AND derived_asset_id = ?
                        ORDER BY source_asset_id
                        """,
                        (room_id, prior["asset_id"]),
                    ).fetchall()
                )
                if not _asset_matches(prior, command, prior_sources):
                    raise IdempotencyConflict(
                        f"asset idempotency key {idempotency_key!r} was reused"
                    )
                connection.execute("COMMIT")
                return self.get(room_id, prior["asset_id"])
            if connection.execute(
                "SELECT 1 FROM data_assets WHERE asset_id = ?",
                (asset_id,),
            ).fetchone():
                raise InvalidLifecycleTransition(f"asset {asset_id!r} already exists")
            for source_id in sources:
                source = connection.execute(
                    """
                    SELECT room_id FROM data_assets WHERE asset_id = ?
                    """,
                    (source_id,),
                ).fetchone()
                if source is None or source["room_id"] != room_id:
                    raise InvalidLifecycleTransition(
                        f"source asset {source_id!r} is absent from this room"
                    )
            now = self._clock.now()
            connection.execute(
                """
                INSERT INTO data_assets (
                    asset_id, room_id, policy_version, category, storage_ref,
                    subject_ids_json, content_hash, registered_at,
                    retention_until, idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_id,
                    room_id,
                    policy_version,
                    category,
                    storage_ref,
                    command["subject_ids_json"],
                    content_hash,
                    now.isoformat(),
                    retention_until.isoformat(),
                    idempotency_key,
                ),
            )
            for source_id in sources:
                connection.execute(
                    """
                    INSERT INTO data_lineage (
                        room_id, source_asset_id, derived_asset_id
                    ) VALUES (?, ?, ?)
                    """,
                    (room_id, source_id, asset_id),
                )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
        return self.get(room_id, asset_id)

    def get(self, room_id: str, asset_id: str) -> DataAsset:
        connection = self._event_log._connection
        row = connection.execute(
            """
            SELECT * FROM data_assets WHERE room_id = ? AND asset_id = ?
            """,
            (room_id, asset_id),
        ).fetchone()
        if row is None:
            raise KeyError(f"unknown data asset {asset_id!r}")
        sources = tuple(
            item["source_asset_id"]
            for item in connection.execute(
                """
                SELECT source_asset_id FROM data_lineage
                WHERE room_id = ? AND derived_asset_id = ?
                ORDER BY source_asset_id
                """,
                (room_id, asset_id),
            ).fetchall()
        )
        deletion_records = connection.execute(
            """
            SELECT * FROM deletion_records
            WHERE room_id = ? AND asset_id = ?
            ORDER BY seq
            """,
            (room_id, asset_id),
        ).fetchall()
        requested = next(
            (record for record in deletion_records if record["kind"] == "deletion.requested"),
            None,
        )
        completed = next(
            (
                record
                for record in reversed(deletion_records)
                if record["kind"] == "deletion.completed"
            ),
            None,
        )
        return DataAsset(
            asset_id=asset_id,
            room_id=room_id,
            policy_version=row["policy_version"],
            category=row["category"],
            storage_ref=row["storage_ref"],
            subject_ids=tuple(json.loads(row["subject_ids_json"])),
            content_hash=row["content_hash"],
            registered_at=datetime.fromisoformat(row["registered_at"]),
            retention_until=datetime.fromisoformat(row["retention_until"]),
            source_asset_ids=sources,
            deletion_requested_at=(
                None if requested is None else datetime.fromisoformat(requested["occurred_at"])
            ),
            deleted_at=(
                None if completed is None else datetime.fromisoformat(completed["occurred_at"])
            ),
            deletion_proof_ref=None if completed is None else completed["proof_ref"],
        )

    def due_for_deletion(
        self,
        room_id: str,
        *,
        through: datetime | None = None,
    ) -> tuple[DataAsset, ...]:
        cutoff = through or self._clock.now()
        require_utc(cutoff, "through")
        rows = self._event_log._connection.execute(
            """
            SELECT asset_id FROM data_assets
            WHERE room_id = ? AND retention_until <= ?
            ORDER BY retention_until, asset_id
            """,
            (room_id, cutoff.isoformat()),
        ).fetchall()
        return tuple(asset for row in rows if (asset := self.get(room_id, row["asset_id"])).active)

    def deletion_plan(self, room_id: str, asset_id: str) -> tuple[str, ...]:
        self.get(room_id, asset_id)
        connection = self._event_log._connection
        planned: list[str] = []
        visited: set[str] = set()

        def visit(current_id: str) -> None:
            if current_id in visited:
                return
            visited.add(current_id)
            children = connection.execute(
                """
                SELECT derived_asset_id FROM data_lineage
                WHERE room_id = ? AND source_asset_id = ?
                ORDER BY derived_asset_id
                """,
                (room_id, current_id),
            ).fetchall()
            for child in children:
                visit(child["derived_asset_id"])
            planned.append(current_id)

        visit(asset_id)
        return tuple(planned)

    def request_deletion(
        self,
        room_id: str,
        *,
        asset_id: str,
        reason: str,
        idempotency_key: str,
    ) -> tuple[DataAsset, ...]:
        if not reason.strip():
            raise ValueError("deletion reason must not be blank")
        plan = self.deletion_plan(room_id, asset_id)
        for planned_id in plan:
            self._append_deletion(
                room_id=room_id,
                asset_id=planned_id,
                kind="deletion.requested",
                reason=reason,
                proof_ref=None,
                idempotency_key=f"{idempotency_key}:{planned_id}",
            )
        return tuple(self.get(room_id, planned_id) for planned_id in plan)

    def complete_deletion(
        self,
        room_id: str,
        *,
        asset_id: str,
        proof_ref: str,
        idempotency_key: str,
    ) -> DataAsset:
        if not proof_ref.strip():
            raise ValueError("proof_ref must not be blank")
        asset = self.get(room_id, asset_id)
        if asset.deletion_requested_at is None:
            raise InvalidLifecycleTransition("deletion must be requested first")
        if asset.deleted_at is not None:
            return asset
        children = self._event_log._connection.execute(
            """
            SELECT derived_asset_id FROM data_lineage
            WHERE room_id = ? AND source_asset_id = ?
            ORDER BY derived_asset_id
            """,
            (room_id, asset_id),
        ).fetchall()
        remaining = [
            row["derived_asset_id"]
            for row in children
            if self.get(room_id, row["derived_asset_id"]).active
        ]
        if remaining:
            raise InvalidLifecycleTransition(f"derived assets must be deleted first: {remaining}")
        self._append_deletion(
            room_id=room_id,
            asset_id=asset_id,
            kind="deletion.completed",
            reason="storage_erasure_verified",
            proof_ref=proof_ref,
            idempotency_key=idempotency_key,
        )
        return self.get(room_id, asset_id)

    def _append_deletion(
        self,
        *,
        room_id: str,
        asset_id: str,
        kind: str,
        reason: str,
        proof_ref: str | None,
        idempotency_key: str,
    ) -> None:
        connection = self._event_log._connection
        connection.execute("BEGIN IMMEDIATE")
        try:
            prior = connection.execute(
                """
                SELECT * FROM deletion_records
                WHERE room_id = ? AND idempotency_key = ?
                """,
                (room_id, idempotency_key),
            ).fetchone()
            if prior is not None:
                if any(
                    (
                        prior["asset_id"] != asset_id,
                        prior["kind"] != kind,
                        prior["reason"] != reason,
                        prior["proof_ref"] != proof_ref,
                    )
                ):
                    raise IdempotencyConflict(
                        f"deletion idempotency key {idempotency_key!r} was reused"
                    )
                connection.execute("COMMIT")
                return
            if (
                connection.execute(
                    """
                SELECT 1 FROM data_assets WHERE room_id = ? AND asset_id = ?
                """,
                    (room_id, asset_id),
                ).fetchone()
                is None
            ):
                raise KeyError(f"unknown data asset {asset_id!r}")
            seq_row = connection.execute(
                """
                SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq
                FROM deletion_records WHERE room_id = ?
                """,
                (room_id,),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO deletion_records (
                    record_id, room_id, seq, asset_id, kind, reason, proof_ref,
                    occurred_at, idempotency_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _stable_id("deletion", room_id, idempotency_key),
                    room_id,
                    int(seq_row["next_seq"]),
                    asset_id,
                    kind,
                    reason,
                    proof_ref,
                    self._clock.now().isoformat(),
                    idempotency_key,
                ),
            )
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _asset_matches(
    row: object,
    command: dict[str, object],
    source_asset_ids: tuple[str, ...],
) -> bool:
    return all(
        (
            row["asset_id"] == command["asset_id"],
            row["policy_version"] == command["policy_version"],
            row["category"] == command["category"],
            row["storage_ref"] == command["storage_ref"],
            row["subject_ids_json"] == command["subject_ids_json"],
            row["content_hash"] == command["content_hash"],
            row["retention_until"] == command["retention_until"],
            source_asset_ids == tuple(sorted(command["source_asset_ids"])),
        )
    )


def _stable_id(prefix: str, namespace: str, key: str) -> str:
    digest = hashlib.sha256(
        json.dumps([namespace, key], separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return f"{prefix}_{digest}"
