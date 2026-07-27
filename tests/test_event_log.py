from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from hermano_agents.event_log import (
    LATEST_DATABASE_VERSION,
    IdempotencyConflict,
    SQLiteRoomEventLog,
)

NOW = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


class SQLiteRoomEventLogTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(self.database)

    def tearDown(self) -> None:
        self.log.close()
        self.temporary_directory.cleanup()

    def append(self, room_id: str, idempotency_key: str, payload: dict[str, object]):
        return self.log.append(
            event_id=f"event-{room_id}-{idempotency_key}",
            room_id=room_id,
            kind="test.appended",
            aggregate_id="aggregate-1",
            occurred_at=NOW,
            payload=payload,
            policy_version="policy-v1",
            consent_version="consent-v1",
            idempotency_key=idempotency_key,
        )

    def test_sequences_are_monotonic_per_room(self) -> None:
        first = self.append("alpha", "one", {"value": 1})
        second = self.append("alpha", "two", {"value": 2})
        other_room = self.append("beta", "one", {"value": 3})

        self.assertEqual((first.seq, second.seq, other_room.seq), (1, 2, 1))

    def test_fresh_database_records_ordered_migrations(self) -> None:
        self.assertEqual(self.log.database_version, LATEST_DATABASE_VERSION)
        self.assertEqual(
            self.log.applied_migrations,
            tuple(range(1, LATEST_DATABASE_VERSION + 1)),
        )

    def test_identical_retry_returns_original_event(self) -> None:
        first = self.append("alpha", "one", {"nested": {"value": 1}})
        retried = self.append("alpha", "one", {"nested": {"value": 1}})

        self.assertEqual(retried, first)
        self.assertEqual(len(self.log.events("alpha")), 1)

    def test_idempotency_key_reuse_with_changed_payload_fails(self) -> None:
        self.append("alpha", "one", {"value": 1})

        with self.assertRaises(IdempotencyConflict):
            self.append("alpha", "one", {"value": 2})

    def test_snapshot_is_stable_and_respects_causal_cutoff(self) -> None:
        self.append("alpha", "one", {"value": 1})
        frozen = self.log.snapshot("alpha")
        self.append("alpha", "two", {"value": 2})

        replayed_frozen = self.log.snapshot("alpha", through_seq=frozen.seq)
        current = self.log.snapshot("alpha")
        self.assertEqual(replayed_frozen, frozen)
        self.assertNotEqual(current.content_hash, frozen.content_hash)
        self.assertEqual([event.payload["value"] for event in frozen.events], [1])

    def test_snapshot_payload_is_deeply_immutable(self) -> None:
        self.append("alpha", "one", {"nested": {"items": [1, 2]}})
        event = self.log.snapshot("alpha").events[0]

        with self.assertRaises(TypeError):
            event.payload["new"] = "value"  # type: ignore[index]
        with self.assertRaises(TypeError):
            event.payload["nested"]["new"] = "value"  # type: ignore[index]

    def test_log_reopens_with_sequences_and_snapshot_hash_intact(self) -> None:
        self.append("alpha", "one", {"value": 1})
        before_restart = self.log.snapshot("alpha")
        self.log.close()
        self.log = SQLiteRoomEventLog(self.database)

        after_restart = self.log.snapshot("alpha")
        next_event = self.append("alpha", "two", {"value": 2})
        self.assertEqual(after_restart, before_restart)
        self.assertEqual(next_event.seq, 2)

    def test_legacy_event_table_upgrades_in_place(self) -> None:
        legacy_database = Path(self.temporary_directory.name) / "legacy.sqlite3"
        connection = sqlite3.connect(legacy_database)
        connection.execute(
            """
            CREATE TABLE room_events (
                room_id TEXT NOT NULL,
                seq INTEGER NOT NULL,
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
        connection.execute(
            """
            INSERT INTO room_events (
                room_id, seq, event_id, kind, aggregate_id, occurred_at,
                payload_json, policy_version, consent_version, idempotency_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-room",
                1,
                "legacy-event",
                "legacy.created",
                "legacy-aggregate",
                NOW.isoformat(),
                '{"value":1}',
                "policy-v1",
                "consent-v1",
                "legacy-key",
            ),
        )
        connection.commit()
        connection.close()

        with SQLiteRoomEventLog(legacy_database) as upgraded:
            events = upgraded.events("legacy-room")
            self.assertEqual(
                upgraded.applied_migrations,
                tuple(range(1, LATEST_DATABASE_VERSION + 1)),
            )
            self.assertEqual(events[0].payload["value"], 1)
            appended = upgraded.append(
                event_id="post-upgrade-event",
                room_id="legacy-room",
                kind="test.appended",
                aggregate_id="legacy-aggregate",
                occurred_at=NOW,
                payload={"value": 2},
                policy_version="policy-v1",
                consent_version="consent-v1",
                idempotency_key="post-upgrade",
            )
            self.assertEqual(appended.seq, 2)


if __name__ == "__main__":
    unittest.main()
