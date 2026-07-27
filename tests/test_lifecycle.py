from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hermano_agents import (
    DataLifecycleRegistry,
    FakeClock,
    IdempotencyConflict,
    InvalidLifecycleTransition,
    SQLiteRoomEventLog,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


class DataLifecycleRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(self.database)
        self.clock = FakeClock(START)
        self.lifecycle = DataLifecycleRegistry(self.log, self.clock)

    def tearDown(self) -> None:
        self.log.close()
        self.temporary_directory.cleanup()

    def register(
        self,
        asset_id: str,
        *,
        category: str,
        sources: tuple[str, ...] = (),
        retention: timedelta = timedelta(days=30),
    ):
        return self.lifecycle.register_asset(
            "room-alpha",
            asset_id=asset_id,
            policy_version="retention-v1",
            category=category,
            storage_ref=f"vault://room-alpha/{asset_id}",
            subject_ids=("hermano-a",),
            content_hash=f"sha256:{asset_id}",
            retention_until=self.clock.now() + retention,
            source_asset_ids=sources,
            idempotency_key=f"register:{asset_id}",
        )

    def test_retention_deadline_and_lineage_survive_restart(self) -> None:
        source = self.register("source-1", category="imported_chat")
        derived = self.register(
            "replay-1",
            category="replay_episode",
            sources=(source.asset_id,),
            retention=timedelta(days=10),
        )
        self.log.close()
        self.log = SQLiteRoomEventLog(self.database)
        self.lifecycle = DataLifecycleRegistry(self.log, self.clock)

        rebuilt = self.lifecycle.get("room-alpha", derived.asset_id)

        self.assertEqual(rebuilt.source_asset_ids, ("source-1",))
        self.assertEqual(
            self.lifecycle.deletion_plan("room-alpha", source.asset_id),
            ("replay-1", "source-1"),
        )
        self.clock.advance(timedelta(days=10))
        self.assertEqual(
            [asset.asset_id for asset in self.lifecycle.due_for_deletion("room-alpha")],
            ["replay-1"],
        )

    def test_deletion_drill_requires_derived_storage_erasure_first(self) -> None:
        source = self.register("source-1", category="imported_chat")
        derived = self.register(
            "replay-1",
            category="replay_episode",
            sources=(source.asset_id,),
        )
        requested = self.lifecycle.request_deletion(
            "room-alpha",
            asset_id=source.asset_id,
            reason="participant_revocation",
            idempotency_key="delete-source-tree",
        )
        self.assertEqual(
            [asset.asset_id for asset in requested],
            ["replay-1", "source-1"],
        )

        with self.assertRaisesRegex(
            InvalidLifecycleTransition,
            "derived assets",
        ):
            self.lifecycle.complete_deletion(
                "room-alpha",
                asset_id=source.asset_id,
                proof_ref="proof://source-too-early",
                idempotency_key="complete-source-too-early",
            )

        deleted_derived = self.lifecycle.complete_deletion(
            "room-alpha",
            asset_id=derived.asset_id,
            proof_ref="proof://vault/replay-1",
            idempotency_key="complete-replay",
        )
        deleted_source = self.lifecycle.complete_deletion(
            "room-alpha",
            asset_id=source.asset_id,
            proof_ref="proof://vault/source-1",
            idempotency_key="complete-source",
        )

        self.assertFalse(deleted_derived.active)
        self.assertFalse(deleted_source.active)
        self.assertEqual(
            deleted_source.deletion_proof_ref,
            "proof://vault/source-1",
        )
        self.assertEqual(self.lifecycle.due_for_deletion("room-alpha"), ())

    def test_registration_rejects_cross_room_or_missing_lineage(self) -> None:
        with self.assertRaisesRegex(
            InvalidLifecycleTransition,
            "absent from this room",
        ):
            self.register(
                "derived-without-source",
                category="embedding",
                sources=("missing-source",),
            )

    def test_asset_registration_is_idempotent_but_rejects_changed_retention(self) -> None:
        first = self.register("source-1", category="imported_chat")
        retried = self.register("source-1", category="imported_chat")
        self.assertEqual(retried, first)

        with self.assertRaises(IdempotencyConflict):
            self.lifecycle.register_asset(
                "room-alpha",
                asset_id="source-1",
                policy_version="retention-v1",
                category="imported_chat",
                storage_ref="vault://room-alpha/source-1",
                subject_ids=("hermano-a",),
                content_hash="sha256:source-1",
                retention_until=self.clock.now() + timedelta(days=10),
                idempotency_key="register:source-1",
            )


if __name__ == "__main__":
    unittest.main()
