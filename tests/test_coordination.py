from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hermano_agents import (
    BidActionClass,
    BidDecision,
    Claim,
    ConfiguredDelaySampler,
    CoordinationService,
    FakeClock,
    IdempotencyConflict,
    InvalidCoordinationDecision,
    ScoutEventTransitionService,
    ScoutObservation,
    SourceReference,
    SQLiteRoomEventLog,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


class CoordinationServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(database)
        self.clock = FakeClock(START)
        self.scout = ScoutEventTransitionService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
        )
        self.coordination = CoordinationService(
            self.log,
            self.clock,
            policy_version="policy-v1",
            consent_version="consent-v1",
            delay_sampler=ConfiguredDelaySampler(
                minimum_ms=1_000,
                maximum_ms=10_000,
                seed="test-seed",
            ),
        )
        observed = self.scout.observe("room-alpha", self.observation(), idempotency_key="observe-1")
        self.scout.normalize("room-alpha", observed.event_id, idempotency_key="normalize-1")
        self.event = self.scout.queue("room-alpha", observed.event_id, idempotency_key="queue-1")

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

    def create_offer(self):
        self.clock.advance(timedelta(seconds=1))
        return self.coordination.create_new_thread_offer(
            "room-alpha",
            self.event.event_id,
            recipient_ids=("hermano-a", "hermano-b", "hermano-c"),
            bid_window=timedelta(seconds=5),
            cooldown=timedelta(hours=1),
            room_gate_reason_codes=("LOW_PACE", "EVENT_FRESH"),
            idempotency_key="offer-1",
        )

    def record_bid(
        self,
        offer_id: str,
        hermano_id: str,
        idempotency_key: str,
        *,
        redundancy_key: str | None,
        strength: float = 0.7,
    ):
        self.clock.advance(timedelta(milliseconds=100))
        return self.coordination.record_bid(
            "room-alpha",
            offer_id,
            hermano_id=hermano_id,
            decision=BidDecision.BID,
            action_class=BidActionClass.START_OR_BRIDGE,
            strength=strength,
            reason_codes=("SUBJECT_INTEREST",),
            coarse_intent="connect the release to the scheduler discussion",
            redundancy_key=redundancy_key,
            idempotency_key=idempotency_key,
        )

    def advance_to_bid_deadline(self, offer) -> None:
        self.clock.set(offer.bid_deadline)

    def test_offer_uses_pre_offer_snapshot_and_transitions_event(self) -> None:
        before = self.log.snapshot("room-alpha")
        offer = self.create_offer()

        self.assertEqual(offer.inspiration_context_ref.seq, before.seq)
        self.assertEqual(offer.inspiration_context_ref.content_hash, before.content_hash)
        self.assertEqual(self.scout.get("room-alpha", self.event.event_id).state.value, "offered")
        self.assertEqual(offer.recipient_ids, ("hermano-a", "hermano-b", "hermano-c"))

    def test_only_recipients_can_bid_and_pass_has_no_intent(self) -> None:
        offer = self.create_offer()
        self.clock.advance(timedelta(milliseconds=100))

        with self.assertRaisesRegex(InvalidCoordinationDecision, "recipient"):
            self.coordination.record_bid(
                "room-alpha",
                offer.offer_id,
                hermano_id="outsider",
                decision=BidDecision.PASS,
                reason_codes=("LOW_INTEREST",),
                idempotency_key="outsider-pass",
            )
        with self.assertRaisesRegex(ValueError, "cannot include"):
            self.coordination.record_bid(
                "room-alpha",
                offer.offer_id,
                hermano_id="hermano-a",
                decision=BidDecision.PASS,
                action_class=BidActionClass.START_OR_BRIDGE,
                reason_codes=("LOW_INTEREST",),
                idempotency_key="invalid-pass",
            )

    def test_missing_response_is_timeout_not_pass(self) -> None:
        offer = self.create_offer()
        self.clock.advance(timedelta(milliseconds=100))
        passed = self.coordination.record_bid(
            "room-alpha",
            offer.offer_id,
            hermano_id="hermano-c",
            decision=BidDecision.PASS,
            reason_codes=("LOW_INTEREST",),
            idempotency_key="pass-c",
        )
        self.advance_to_bid_deadline(offer)

        allocation = self.coordination.allocate(
            "room-alpha",
            offer.offer_id,
            selected_bid_ids=(),
            grant_ttl=timedelta(minutes=1),
            allocation_reason_codes=("NO_VALID_BIDS",),
            idempotency_key="allocation-1",
        )
        self.assertIn(passed.bid_id, allocation.not_granted_bid_ids)
        self.assertEqual(allocation.timed_out_hermano_ids, ("hermano-a", "hermano-b"))

    def test_new_thread_grants_only_the_strongest_bidder(self) -> None:
        offer = self.create_offer()
        bid_a = self.record_bid(offer.offer_id, "hermano-a", "bid-a", redundancy_key="a")
        bid_b = self.record_bid(
            offer.offer_id,
            "hermano-b",
            "bid-b",
            redundancy_key="b",
            strength=0.9,
        )
        self.advance_to_bid_deadline(offer)

        with self.assertRaisesRegex(InvalidCoordinationDecision, "only one"):
            self.coordination.allocate(
                "room-alpha",
                offer.offer_id,
                selected_bid_ids=(bid_a.bid_id, bid_b.bid_id),
                grant_ttl=timedelta(minutes=1),
                allocation_reason_codes=("FRESH", "CAPACITY_AVAILABLE"),
                idempotency_key="allocation-too-many",
            )
        with self.assertRaisesRegex(InvalidCoordinationDecision, "strongest"):
            self.coordination.allocate(
                "room-alpha",
                offer.offer_id,
                selected_bid_ids=(bid_a.bid_id,),
                grant_ttl=timedelta(minutes=1),
                allocation_reason_codes=("FRESH", "CAPACITY_AVAILABLE"),
                idempotency_key="allocation-weaker",
            )
        allocation = self.coordination.allocate(
            "room-alpha",
            offer.offer_id,
            selected_bid_ids=(bid_b.bid_id,),
            grant_ttl=timedelta(minutes=1),
            allocation_reason_codes=("FRESH", "CAPACITY_AVAILABLE"),
            idempotency_key="allocation-strongest",
        )
        self.assertEqual(
            [grant.hermano_id for grant in allocation.grants],
            ["hermano-b"],
        )

    def test_reactive_offer_allows_two_simultaneous_grants(self) -> None:
        self.log.append(
            event_id="trigger-event",
            room_id="room-alpha",
            kind="chat.message_committed",
            aggregate_id="trigger-generation",
            occurred_at=self.clock.now(),
            payload={
                "message_id": "message-trigger",
                "generation_id": "generation-trigger",
                "hermano_id": "human-a",
                "text": "What does everyone think?",
                "claims": [],
                "emitted_at": self.clock.now().isoformat(),
                "outbox_key": "chat:generation-trigger",
            },
            policy_version="policy-v1",
            consent_version="consent-v1",
            idempotency_key="trigger-message",
        )
        self.clock.advance(timedelta(milliseconds=1))
        offer = self.coordination.create_reactive_offer(
            "room-alpha",
            trigger_message_id="message-trigger",
            thread_id="thread-project-x",
            recipient_ids=("hermano-a", "hermano-b"),
            bid_window=timedelta(seconds=5),
            cooldown=timedelta(minutes=5),
            room_gate_reason_codes=("DIRECT_QUESTION", "CAPACITY_AVAILABLE"),
            idempotency_key="reactive-offer",
        )
        reactive_bids = []
        for hermano_id in ("hermano-a", "hermano-b"):
            self.clock.advance(timedelta(milliseconds=10))
            reactive_bids.append(
                self.coordination.record_bid(
                    "room-alpha",
                    offer.offer_id,
                    hermano_id=hermano_id,
                    decision=BidDecision.BID,
                    action_class=BidActionClass.RESPOND_OR_REACT,
                    strength=0.8,
                    reason_codes=("DIRECT_ADDRESS",),
                    coarse_intent="respond to the ongoing discussion",
                    redundancy_key=f"response:{hermano_id}",
                    idempotency_key=f"reactive-bid:{hermano_id}",
                )
            )
        self.advance_to_bid_deadline(offer)
        allocation = self.coordination.allocate(
            "room-alpha",
            offer.offer_id,
            selected_bid_ids=tuple(bid.bid_id for bid in reactive_bids),
            grant_ttl=timedelta(minutes=1),
            allocation_reason_codes=("FRESH", "CAPACITY_AVAILABLE"),
            idempotency_key="reactive-allocation",
        )

        self.assertEqual(
            {grant.hermano_id for grant in allocation.grants},
            {"hermano-a", "hermano-b"},
        )

    def test_allocation_rejects_passes_and_redundant_openings(self) -> None:
        offer = self.create_offer()
        bid_a = self.record_bid(offer.offer_id, "hermano-a", "bid-a", redundancy_key="same-opening")
        bid_b = self.record_bid(offer.offer_id, "hermano-b", "bid-b", redundancy_key="same-opening")
        self.clock.advance(timedelta(milliseconds=100))
        passed = self.coordination.record_bid(
            "room-alpha",
            offer.offer_id,
            hermano_id="hermano-c",
            decision=BidDecision.PASS,
            reason_codes=("LOW_INTEREST",),
            idempotency_key="pass-c",
        )
        self.advance_to_bid_deadline(offer)

        with self.assertRaisesRegex(InvalidCoordinationDecision, "actual bids"):
            self.coordination.allocate(
                "room-alpha",
                offer.offer_id,
                selected_bid_ids=(passed.bid_id,),
                grant_ttl=timedelta(minutes=1),
                allocation_reason_codes=("CAPACITY_AVAILABLE",),
                idempotency_key="allocate-pass",
            )
        with self.assertRaisesRegex(InvalidCoordinationDecision, "only one"):
            self.coordination.allocate(
                "room-alpha",
                offer.offer_id,
                selected_bid_ids=(bid_a.bid_id, bid_b.bid_id),
                grant_ttl=timedelta(minutes=1),
                allocation_reason_codes=("CAPACITY_AVAILABLE",),
                idempotency_key="allocate-redundant",
            )

    def test_offer_and_allocation_retries_are_idempotent(self) -> None:
        offer = self.create_offer()
        retried_offer = self.coordination.create_new_thread_offer(
            "room-alpha",
            self.event.event_id,
            recipient_ids=("hermano-a", "hermano-b", "hermano-c"),
            bid_window=timedelta(seconds=5),
            cooldown=timedelta(hours=1),
            room_gate_reason_codes=("LOW_PACE", "EVENT_FRESH"),
            idempotency_key="offer-1",
        )
        self.assertEqual(retried_offer, offer)
        self.advance_to_bid_deadline(offer)
        allocation = self.coordination.allocate(
            "room-alpha",
            offer.offer_id,
            selected_bid_ids=(),
            grant_ttl=timedelta(minutes=1),
            allocation_reason_codes=("NO_VALID_BIDS",),
            idempotency_key="allocation-1",
        )
        self.clock.advance(timedelta(minutes=1))
        self.assertEqual(
            self.coordination.allocate(
                "room-alpha",
                offer.offer_id,
                selected_bid_ids=(),
                grant_ttl=timedelta(minutes=1),
                allocation_reason_codes=("NO_VALID_BIDS",),
                idempotency_key="allocation-1",
            ),
            allocation,
        )
        with self.assertRaises(IdempotencyConflict):
            self.coordination.allocate(
                "room-alpha",
                offer.offer_id,
                selected_bid_ids=(),
                grant_ttl=timedelta(seconds=30),
                allocation_reason_codes=("NO_VALID_BIDS",),
                idempotency_key="allocation-1",
            )

    def test_conductor_reason_codes_cannot_carry_content_directives(self) -> None:
        self.clock.advance(timedelta(seconds=1))

        with self.assertRaisesRegex(ValueError, "uppercase identifiers"):
            self.coordination.create_new_thread_offer(
                "room-alpha",
                self.event.event_id,
                recipient_ids=("hermano-a",),
                bid_window=timedelta(seconds=5),
                cooldown=timedelta(hours=1),
                room_gate_reason_codes=("Tell a joke about the release",),
                idempotency_key="content-like-gate",
            )


if __name__ == "__main__":
    unittest.main()
