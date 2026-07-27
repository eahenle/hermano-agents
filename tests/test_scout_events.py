from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from policy_helpers import configured_policy

from hermano_agents import (
    Claim,
    FakeClock,
    IdempotencyConflict,
    InvalidScoutTransition,
    PolicyDenied,
    ScoutEventState,
    ScoutEventTransitionService,
    ScoutObservation,
    SourceReference,
    SQLiteRoomEventLog,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


def observation() -> ScoutObservation:
    return ScoutObservation(
        kind="technical_release",
        title="Project X 2.1 released",
        summary="The release adds a scheduler API.",
        facts=(Claim("Version 2.1 was published", "prov-1"),),
        observed_at=START,
        source_published_at=START - timedelta(minutes=20),
        ingested_at=START + timedelta(seconds=2),
        expires_at=START + timedelta(hours=1),
        dedupe_key="project-x:2.1",
        sensitivity="public",
        source_refs=(SourceReference("prov-1", "auth-public"),),
    )


class ScoutEventTransitionServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(database)
        self.clock = FakeClock(START + timedelta(seconds=2))
        self.policy = configured_policy(self.log, self.clock, participant_ids=())
        self.service = ScoutEventTransitionService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
            policy_registry=self.policy,
        )

    def tearDown(self) -> None:
        self.log.close()
        self.temporary_directory.cleanup()

    def observed_event(self):
        return self.service.observe("room-alpha", observation(), idempotency_key="observe-1")

    def queued_event(self):
        event = self.observed_event()
        self.service.normalize("room-alpha", event.event_id, idempotency_key="normalize-1")
        return self.service.queue("room-alpha", event.event_id, idempotency_key="queue-1")

    def test_normal_lifecycle_replays_from_durable_log(self) -> None:
        queued = self.queued_event()
        offered = self.service.offer(
            "room-alpha",
            queued.event_id,
            reason_codes=("LOW_PACE", "EVENT_FRESH"),
            idempotency_key="offer-1",
        )

        self.assertEqual(offered.state, ScoutEventState.OFFERED)
        self.assertEqual(offered.latest_seq, 4)
        rebuilt = ScoutEventTransitionService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
            policy_registry=self.policy,
        ).get("room-alpha", offered.event_id)
        self.assertEqual(rebuilt, offered)

    def test_transition_retry_is_idempotent_even_after_clock_advances(self) -> None:
        event = self.observed_event()
        first = self.service.normalize("room-alpha", event.event_id, idempotency_key="normalize-1")
        self.clock.advance(timedelta(minutes=1))
        retried = self.service.normalize(
            "room-alpha", event.event_id, idempotency_key="normalize-1"
        )

        self.assertEqual(retried, first)
        self.assertEqual(len(self.log.events("room-alpha")), 2)

    def test_observation_retry_is_idempotent(self) -> None:
        first = self.observed_event()
        self.clock.advance(timedelta(minutes=1))
        retried = self.observed_event()

        self.assertEqual(retried, first)
        self.assertEqual(len(self.log.events("room-alpha")), 1)

    def test_idempotency_key_cannot_be_reused_for_another_transition(self) -> None:
        event = self.observed_event()
        self.service.normalize("room-alpha", event.event_id, idempotency_key="transition-1")

        with self.assertRaises(IdempotencyConflict):
            self.service.queue("room-alpha", event.event_id, idempotency_key="transition-1")

    def test_illegal_transition_does_not_append(self) -> None:
        event = self.observed_event()

        with self.assertRaises(InvalidScoutTransition):
            self.service.offer(
                "room-alpha",
                event.event_id,
                reason_codes=("LOW_PACE",),
                idempotency_key="offer-too-early",
            )
        self.assertEqual(len(self.log.events("room-alpha")), 1)

    def test_deferral_respects_retry_and_expiry(self) -> None:
        queued = self.queued_event()
        retry_at = self.clock.now() + timedelta(minutes=10)
        deferred = self.service.defer(
            "room-alpha",
            queued.event_id,
            retry_not_before=retry_at,
            reason_codes=("ROOM_HIGH_INTENSITY",),
            idempotency_key="defer-1",
        )
        self.assertEqual(deferred.state, ScoutEventState.DEFERRED)
        self.assertEqual(deferred.attempt_count, 1)

        with self.assertRaises(InvalidScoutTransition):
            self.service.queue("room-alpha", queued.event_id, idempotency_key="premature-requeue")
        self.clock.set(retry_at)
        requeued = self.service.queue("room-alpha", queued.event_id, idempotency_key="requeue-1")
        self.assertEqual(requeued.state, ScoutEventState.QUEUED)

        self.clock.set(observation().expires_at)
        with self.assertRaises(InvalidScoutTransition):
            self.service.offer(
                "room-alpha",
                queued.event_id,
                reason_codes=("EVENT_FRESH",),
                idempotency_key="expired-offer",
            )
        expired = self.service.expire("room-alpha", queued.event_id, idempotency_key="expire-1")
        self.assertEqual(expired.state, ScoutEventState.EXPIRED)
        self.clock.advance(timedelta(minutes=1))
        self.assertEqual(
            self.service.expire("room-alpha", queued.event_id, idempotency_key="expire-1"),
            expired,
        )

    def test_new_transition_cannot_cross_policy_or_consent_version(self) -> None:
        event = self.observed_event()
        changed_policy = ScoutEventTransitionService(
            self.log,
            self.clock,
            policy_version="policy-v2",
            consent_version="consent-v1",
            policy_registry=self.policy,
        )

        with self.assertRaisesRegex(InvalidScoutTransition, "versions must match"):
            changed_policy.normalize(
                "room-alpha", event.event_id, idempotency_key="normalize-new-policy"
            )

    def test_claims_require_authorized_provenance(self) -> None:
        with self.assertRaisesRegex(ValueError, "unauthorized provenance"):
            ScoutObservation(
                kind="technical_release",
                title="Release",
                summary="Summary",
                facts=(Claim("Unsupported claim", "prov-missing"),),
                observed_at=START,
                source_published_at=None,
                ingested_at=START,
                expires_at=START + timedelta(hours=1),
                dedupe_key="release",
                sensitivity="public",
                source_refs=(SourceReference("prov-1", "auth-public"),),
            )

    def test_revoked_source_cannot_be_ingested(self) -> None:
        self.policy.revoke_source(
            "room-alpha",
            authorization_id="auth-public",
            policy_version="policy-v1",
            idempotency_key="revoke-source",
        )

        with self.assertRaisesRegex(PolicyDenied, "revoked"):
            self.service.observe(
                "room-alpha",
                observation(),
                idempotency_key="observe-after-revocation",
            )


if __name__ == "__main__":
    unittest.main()
