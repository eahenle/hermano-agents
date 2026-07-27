from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from policy_helpers import configured_policy

from hermano_agents import (
    AuthoringService,
    BidActionClass,
    BidDecision,
    Claim,
    ConfiguredDelaySampler,
    CoordinationService,
    FakeClock,
    InvalidAuthoringTransition,
    PolicyDenied,
    RevalidationAction,
    ScoutEventTransitionService,
    ScoutObservation,
    SourceReference,
    SQLiteRoomEventLog,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


class AuthoringServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(database)
        self.clock = FakeClock(START)
        self.delay_sampler = ConfiguredDelaySampler(
            minimum_ms=1_000,
            maximum_ms=3_000,
            seed="authoring-tests",
        )
        self.policy = configured_policy(self.log, self.clock)
        self.scout = ScoutEventTransitionService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
            policy_registry=self.policy,
        )
        self.coordination = CoordinationService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
            delay_sampler=self.delay_sampler,
            policy_registry=self.policy,
        )
        self.authoring = AuthoringService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
            delay_sampler=self.delay_sampler,
            policy_registry=self.policy,
        )
        observed = self.scout.observe("room-alpha", self.observation(), idempotency_key="observe-1")
        self.scout.normalize("room-alpha", observed.event_id, idempotency_key="normalize-1")
        queued = self.scout.queue("room-alpha", observed.event_id, idempotency_key="queue-1")
        self.clock.advance(timedelta(seconds=1))
        self.offer = self.coordination.create_new_thread_offer(
            "room-alpha",
            queued.event_id,
            recipient_ids=("hermano-a", "hermano-b"),
            bid_window=timedelta(seconds=5),
            cooldown=timedelta(hours=1),
            room_gate_reason_codes=("LOW_PACE", "EVENT_FRESH"),
            idempotency_key="offer-1",
        )
        self.clock.advance(timedelta(milliseconds=100))
        bid_a = self.bid("hermano-a", "bid-a", "opening-a")
        self.clock.advance(timedelta(milliseconds=100))
        self.bid("hermano-b", "bid-b", "opening-b")
        self.clock.set(self.offer.bid_deadline)
        self.allocation = self.coordination.allocate(
            "room-alpha",
            self.offer.offer_id,
            selected_bid_ids=(bid_a.bid_id,),
            grant_ttl=timedelta(minutes=10),
            allocation_reason_codes=("FRESH", "CAPACITY_AVAILABLE"),
            idempotency_key="allocation-1",
        )

    def tearDown(self) -> None:
        self.log.close()
        self.temporary_directory.cleanup()

    @staticmethod
    def observation() -> ScoutObservation:
        return ScoutObservation(
            kind="technical_release",
            title="Project X 2.1 released",
            summary="The release adds a scheduler API.",
            facts=(Claim("Version 2.1 was published", "prov-1"),),
            observed_at=START,
            source_published_at=START - timedelta(minutes=20),
            ingested_at=START,
            expires_at=START + timedelta(hours=2),
            dedupe_key="project-x:2.1",
            sensitivity="public",
            source_refs=(SourceReference("prov-1", "auth-public"),),
        )

    def bid(self, hermano_id: str, key: str, redundancy_key: str):
        return self.coordination.record_bid(
            "room-alpha",
            self.offer.offer_id,
            hermano_id=hermano_id,
            decision=BidDecision.BID,
            action_class=BidActionClass.START_OR_BRIDGE,
            strength=0.7,
            reason_codes=("SUBJECT_INTEREST",),
            coarse_intent="connect the release to the scheduler discussion",
            redundancy_key=redundancy_key,
            idempotency_key=key,
        )

    def task(self, index: int = 0):
        return self.allocation.grants[index].task

    def claim(self, index: int = 0, *, worker_id: str = "worker-a", key: str = "claim-1"):
        task = self.task(index)
        self.clock.set(task.scheduled_for)
        return self.authoring.claim_due_task(
            "room-alpha",
            task.task_id,
            worker_id=worker_id,
            lease_duration=timedelta(minutes=1),
            idempotency_key=key,
        )

    def append_chat_message(self, key: str):
        return self.log.append(
            event_id=f"log-{key}",
            room_id="room-alpha",
            kind="chat.message_committed",
            aggregate_id=f"message-{key}",
            occurred_at=self.clock.now(),
            payload={"message_id": f"message-{key}", "text": "A later room message"},
            policy_version="policy-v1",
            consent_version="consent-v1",
            idempotency_key=key,
        )

    def test_task_cannot_be_claimed_before_persisted_deadline(self) -> None:
        with self.assertRaisesRegex(InvalidAuthoringTransition, "not due"):
            self.authoring.claim_due_task(
                "room-alpha",
                self.task().task_id,
                worker_id="worker-a",
                lease_duration=timedelta(minutes=1),
                idempotency_key="early-claim",
            )

    def test_consent_revocation_stops_due_task_before_authorship(self) -> None:
        task = self.task()
        self.clock.set(task.scheduled_for)
        self.policy.revoke_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            idempotency_key="revoke-before-claim",
        )

        with self.assertRaisesRegex(PolicyDenied, "revoked"):
            self.authoring.claim_due_task(
                "room-alpha",
                task.task_id,
                worker_id="worker-a",
                lease_duration=timedelta(minutes=1),
                idempotency_key="claim-after-revocation",
            )

    def test_source_revocation_stops_revalidation(self) -> None:
        claim = self.claim()
        self.policy.revoke_source(
            "room-alpha",
            authorization_id="auth-public",
            policy_version="policy-v1",
            idempotency_key="revoke-source-before-revalidation",
        )

        with self.assertRaisesRegex(PolicyDenied, "revoked"):
            self.authoring.revalidate(
                "room-alpha",
                claim.task_id,
                worker_id=claim.worker_id,
                decision=RevalidationAction.START_THREAD,
                reason_codes=("EVENT_STILL_RELEVANT",),
                model_version="persona-a-v1",
                prompt_template_version="speak-v1",
                idempotency_key="revalidate-after-source-revocation",
            )

    def test_expired_lease_can_be_reclaimed_but_old_worker_loses_authority(self) -> None:
        first = self.claim()
        self.clock.set(first.lease_expires_at)
        second = self.authoring.claim_due_task(
            "room-alpha",
            first.task_id,
            worker_id="worker-b",
            lease_duration=timedelta(minutes=1),
            idempotency_key="claim-2",
        )
        self.assertEqual(second.attempt, 2)

        with self.assertRaisesRegex(InvalidAuthoringTransition, "active lease"):
            self.authoring.revalidate(
                "room-alpha",
                first.task_id,
                worker_id="worker-a",
                decision=RevalidationAction.WITHDRAW,
                reason_codes=("ALREADY_COVERED",),
                idempotency_key="old-worker-revalidation",
            )

    def test_withdrawal_is_successful_without_preparing_generation(self) -> None:
        claim = self.claim()
        decision = self.authoring.revalidate(
            "room-alpha",
            claim.task_id,
            worker_id=claim.worker_id,
            decision=RevalidationAction.WITHDRAW,
            reason_codes=("ALREADY_COVERED",),
            idempotency_key="withdraw-1",
        )
        self.assertIsNone(decision.prepared_generation)

        with self.assertRaisesRegex(InvalidAuthoringTransition, "text revalidation"):
            self.authoring.begin_generation(
                "room-alpha",
                claim.task_id,
                worker_id=claim.worker_id,
                idempotency_key="start-after-withdraw",
            )

    def test_text_revalidation_freezes_context_before_later_messages(self) -> None:
        claim = self.claim()
        before_revalidation = self.log.snapshot("room-alpha")
        decision = self.authoring.revalidate(
            "room-alpha",
            claim.task_id,
            worker_id=claim.worker_id,
            decision=RevalidationAction.START_THREAD,
            reason_codes=("EVENT_STILL_RELEVANT",),
            model_version="persona-a-v1",
            prompt_template_version="speak-v1",
            idempotency_key="revalidate-text-1",
        )
        self.assertEqual(decision.authorship_context_ref.seq, before_revalidation.seq)
        self.clock.advance(timedelta(milliseconds=50))
        later_message = self.append_chat_message("later-message")
        generation = self.authoring.begin_generation(
            "room-alpha",
            claim.task_id,
            worker_id=claim.worker_id,
            idempotency_key="generation-start-1",
        )
        frozen = self.authoring.generation_context("room-alpha", generation.generation_id)

        self.assertEqual(frozen.seq, before_revalidation.seq)
        self.assertLess(generation.context_cutoff_seq, later_message.seq)
        self.assertNotIn(later_message.event_id, {event.event_id for event in frozen.events})
        self.assertEqual(frozen.content_hash, generation.context_hash)

    def test_new_thread_task_cannot_revalidate_as_reply_or_reaction(self) -> None:
        claim = self.claim()

        with self.assertRaisesRegex(InvalidAuthoringTransition, "cannot.*replies"):
            self.authoring.revalidate(
                "room-alpha",
                claim.task_id,
                worker_id=claim.worker_id,
                decision=RevalidationAction.REPLY,
                reason_codes=("DIRECT_ADDRESS",),
                model_version="persona-a-v1",
                prompt_template_version="speak-v1",
                idempotency_key="invalid-reply",
            )
        with self.assertRaisesRegex(InvalidAuthoringTransition, "cannot.*reactions"):
            self.authoring.revalidate(
                "room-alpha",
                claim.task_id,
                worker_id=claim.worker_id,
                decision=RevalidationAction.REACT,
                reason_codes=("ACKNOWLEDGE",),
                target_message_id="message-unrelated",
                reaction="🎉",
                idempotency_key="invalid-reaction",
            )

    def test_reclaimed_task_can_start_already_prepared_generation(self) -> None:
        first_claim = self.claim()
        decision = self.authoring.revalidate(
            "room-alpha",
            first_claim.task_id,
            worker_id=first_claim.worker_id,
            decision=RevalidationAction.START_THREAD,
            reason_codes=("EVENT_STILL_RELEVANT",),
            model_version="persona-a-v1",
            prompt_template_version="speak-v1",
            idempotency_key="revalidate-before-crash",
        )
        self.clock.set(first_claim.lease_expires_at)
        recovered_claim = self.authoring.claim_due_task(
            "room-alpha",
            first_claim.task_id,
            worker_id="worker-recovery",
            lease_duration=timedelta(minutes=1),
            idempotency_key="recovery-claim",
        )
        generation = self.authoring.begin_generation(
            "room-alpha",
            first_claim.task_id,
            worker_id=recovered_claim.worker_id,
            idempotency_key="recovered-generation-start",
        )

        assert decision.prepared_generation is not None
        self.assertEqual(
            generation.generation_id,
            decision.prepared_generation.generation_id,
        )


if __name__ == "__main__":
    unittest.main()
