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
    ChatService,
    Claim,
    ConfiguredDelaySampler,
    CoordinationService,
    FakeClock,
    GroundingViolation,
    InvalidChatTransition,
    OutputClaim,
    OutputClaimKind,
    PolicyDenied,
    RevalidationAction,
    ScoutEventTransitionService,
    ScoutObservation,
    SourceReference,
    SQLiteRoomEventLog,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)


class ChatServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        database = Path(self.temporary_directory.name) / "events.sqlite3"
        self.log = SQLiteRoomEventLog(database)
        self.clock = FakeClock(START)
        self.delay_sampler = ConfiguredDelaySampler(
            minimum_ms=1_000,
            maximum_ms=3_000,
            seed="chat-tests",
        )
        self.policy = configured_policy(
            self.log,
            self.clock,
            participant_ids=("hermano-a", "hermano-b"),
        )
        common = {
            "policy_version": "policy-v1",
            "consent_version": "consent-v1",
            "policy_registry": self.policy,
        }
        self.scout = ScoutEventTransitionService(self.log, self.clock, **common)
        self.coordination = CoordinationService(
            self.log, self.clock, delay_sampler=self.delay_sampler, **common
        )
        self.authoring = AuthoringService(
            self.log, self.clock, delay_sampler=self.delay_sampler, **common
        )
        self.chat = ChatService(self.log, self.clock, delay_sampler=self.delay_sampler, **common)
        observed = self.scout.observe("room-alpha", self.observation(), idempotency_key="observe-1")
        self.scout.normalize("room-alpha", observed.event_id, idempotency_key="normalize-1")
        self.scout.queue("room-alpha", observed.event_id, idempotency_key="queue-1")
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
                "text": "Version 2.1 was published. What does everyone think?",
                "claims": [
                    {
                        "text": "Version 2.1 was published",
                        "kind": "external_fact",
                        "provenance_id": "prov-1",
                    }
                ],
                "emitted_at": self.clock.now().isoformat(),
                "outbox_key": "chat:generation-trigger",
            },
            policy_version="policy-v1",
            consent_version="consent-v1",
            idempotency_key="trigger-message",
        )
        self.clock.advance(timedelta(seconds=1))
        offer = self.coordination.create_reactive_offer(
            "room-alpha",
            trigger_message_id="message-trigger",
            thread_id="thread-project-x",
            recipient_ids=("hermano-a", "hermano-b"),
            bid_window=timedelta(seconds=5),
            cooldown=timedelta(hours=1),
            room_gate_reason_codes=("LOW_PACE", "EVENT_FRESH"),
            idempotency_key="offer-1",
        )
        self.clock.advance(timedelta(milliseconds=100))
        bid_a = self.bid(offer.offer_id, "hermano-a", "bid-a", "opening-a")
        self.clock.advance(timedelta(milliseconds=100))
        bid_b = self.bid(offer.offer_id, "hermano-b", "bid-b", "opening-b")
        self.clock.set(offer.bid_deadline)
        self.allocation = self.coordination.allocate(
            "room-alpha",
            offer.offer_id,
            selected_bid_ids=(bid_a.bid_id, bid_b.bid_id),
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

    def bid(
        self,
        offer_id: str,
        hermano_id: str,
        key: str,
        redundancy_key: str,
    ):
        return self.coordination.record_bid(
            "room-alpha",
            offer_id,
            hermano_id=hermano_id,
            decision=BidDecision.BID,
            action_class=BidActionClass.RESPOND_OR_REACT,
            strength=0.7,
            reason_codes=("SUBJECT_INTEREST",),
            coarse_intent="connect the release to the scheduler discussion",
            redundancy_key=redundancy_key,
            idempotency_key=key,
        )

    def prepare_generation(self, index: int):
        grant = self.allocation.grants[index]
        if self.clock.now() < grant.task.scheduled_for:
            self.clock.set(grant.task.scheduled_for)
        worker = f"worker-{index}"
        claim = self.authoring.claim_due_task(
            "room-alpha",
            grant.task.task_id,
            worker_id=worker,
            lease_duration=timedelta(minutes=5),
            idempotency_key=f"claim-{index}",
        )
        self.authoring.revalidate(
            "room-alpha",
            claim.task_id,
            worker_id=worker,
            decision=RevalidationAction.REPLY,
            reason_codes=("DIRECT_ADDRESS",),
            model_version=f"persona-{index}-v1",
            prompt_template_version="speak-v1",
            idempotency_key=f"revalidate-{index}",
        )
        return self.authoring.begin_generation(
            "room-alpha",
            claim.task_id,
            worker_id=worker,
            idempotency_key=f"start-{index}",
        )

    def prepare_reaction(self, index: int, reaction: str = "🎉"):
        grant = self.allocation.grants[index]
        if self.clock.now() < grant.task.scheduled_for:
            self.clock.set(grant.task.scheduled_for)
        worker = f"reaction-worker-{index}"
        claim = self.authoring.claim_due_task(
            "room-alpha",
            grant.task.task_id,
            worker_id=worker,
            lease_duration=timedelta(minutes=5),
            idempotency_key=f"reaction-claim-{index}",
        )
        return self.authoring.revalidate(
            "room-alpha",
            claim.task_id,
            worker_id=worker,
            decision=RevalidationAction.REACT,
            reason_codes=("ACKNOWLEDGE",),
            target_message_id="message-trigger",
            reaction=reaction,
            idempotency_key=f"reaction-revalidate-{index}",
        )

    def test_external_facts_require_authorized_provenance(self) -> None:
        generation = self.prepare_generation(0)
        self.clock.advance(timedelta(seconds=1))

        with self.assertRaisesRegex(GroundingViolation, "unauthorized provenance"):
            self.chat.complete_generation(
                "room-alpha",
                generation.generation_id,
                text="Version 2.1 was published.",
                claims=(
                    OutputClaim(
                        "Version 2.1 was published",
                        OutputClaimKind.EXTERNAL_FACT,
                        "prov-unauthorized",
                    ),
                ),
                idempotency_key="complete-unauthorized",
            )
        completion = self.chat.complete_generation(
            "room-alpha",
            generation.generation_id,
            text="Version 2.1 was published.",
            claims=(
                OutputClaim(
                    "Version 2.1 was published",
                    OutputClaimKind.EXTERNAL_FACT,
                    "prov-1",
                ),
            ),
            idempotency_key="complete-grounded",
        )
        self.assertEqual(completion.outbox_key, f"chat:{generation.generation_id}")

    def test_consent_revocation_discards_in_flight_generation_before_completion(
        self,
    ) -> None:
        generation = self.prepare_generation(0)
        self.clock.advance(timedelta(milliseconds=1))
        self.policy.revoke_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            idempotency_key="revoke-during-inference",
        )

        with self.assertRaisesRegex(PolicyDenied, "revoked"):
            self.chat.complete_generation(
                "room-alpha",
                generation.generation_id,
                text="This output must be discarded.",
                claims=(
                    OutputClaim(
                        "This output must be discarded",
                        OutputClaimKind.OPINION,
                    ),
                ),
                idempotency_key="complete-after-revocation",
            )
        self.assertFalse(
            any(event.kind == "generation.completed" for event in self.log.events("room-alpha"))
        )
        discarded = [
            event for event in self.log.events("room-alpha") if event.kind == "generation.discarded"
        ]
        self.assertEqual(len(discarded), 1)
        self.assertEqual(
            discarded[0].payload["reason_code"],
            "POLICY_REVOKED_DURING_INFERENCE",
        )

    def test_personal_facts_default_to_blocked(self) -> None:
        generation = self.prepare_generation(0)
        self.clock.advance(timedelta(seconds=1))

        with self.assertRaisesRegex(GroundingViolation, "personal claim ledger"):
            self.chat.complete_generation(
                "room-alpha",
                generation.generation_id,
                text="I bought a new laptop.",
                claims=(
                    OutputClaim(
                        "I bought a new laptop",
                        OutputClaimKind.PERSONAL_FACT,
                        "prov-personal-missing",
                    ),
                ),
                idempotency_key="complete-personal-fact",
            )

    def test_authorized_personal_claim_can_complete_generation(self) -> None:
        generation = self.prepare_generation(0)
        self.policy.grant_consent(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            purposes=("simulation",),
            data_categories=("fictional_persona", "personal_claims"),
            audiences=("test_sandbox",),
            idempotency_key="extend-consent-for-personal-claims",
        )
        self.policy.authorize_source(
            "room-alpha",
            authorization_id="auth-personal",
            policy_version="policy-v1",
            purposes=("personal_claim_grounding",),
            sensitivities=("personal",),
            expires_at=self.clock.now() + timedelta(hours=1),
            idempotency_key="authorize-personal-source",
        )
        self.policy.grant_personal_claim(
            "room-alpha",
            hermano_id="hermano-a",
            consent_version="consent-v1",
            claim_text="I bought a new laptop",
            provenance_id="prov-personal-laptop",
            source_authorization_id="auth-personal",
            policy_version="policy-v1",
            purposes=("generation",),
            expires_at=self.clock.now() + timedelta(minutes=30),
            idempotency_key="grant-personal-laptop-claim",
        )
        self.clock.advance(timedelta(milliseconds=1))

        completion = self.chat.complete_generation(
            "room-alpha",
            generation.generation_id,
            text="I bought a new laptop.",
            claims=(
                OutputClaim(
                    "I bought a new laptop",
                    OutputClaimKind.PERSONAL_FACT,
                    "prov-personal-laptop",
                ),
            ),
            idempotency_key="complete-authorized-personal-fact",
        )

        self.assertEqual(
            completion.claims[0].provenance_id,
            "prov-personal-laptop",
        )

    def test_outbox_commit_is_effectively_once(self) -> None:
        generation = self.prepare_generation(0)
        self.clock.advance(timedelta(seconds=1))
        self.chat.complete_generation(
            "room-alpha",
            generation.generation_id,
            text="That scheduler API looks useful.",
            claims=(
                OutputClaim(
                    "That scheduler API looks useful",
                    OutputClaimKind.OPINION,
                ),
            ),
            idempotency_key="complete-1",
        )
        self.clock.advance(timedelta(milliseconds=1))
        first = self.chat.commit_message(
            "room-alpha",
            generation.generation_id,
            idempotency_key="commit-1",
        )
        retried = self.chat.commit_message(
            "room-alpha",
            generation.generation_id,
            idempotency_key="commit-after-crash",
        )

        self.assertEqual(retried, first)
        self.assertEqual(
            len(
                [
                    event
                    for event in self.log.events("room-alpha")
                    if event.kind == "chat.message_committed"
                    and event.payload["generation_id"] == generation.generation_id
                ]
            ),
            1,
        )

    def test_reaction_commit_is_effectively_once(self) -> None:
        revalidation = self.prepare_reaction(0)
        self.clock.advance(timedelta(milliseconds=1))

        first = self.chat.commit_reaction(
            "room-alpha",
            revalidation.task_id,
            idempotency_key="reaction-commit-1",
        )
        retried = self.chat.commit_reaction(
            "room-alpha",
            revalidation.task_id,
            idempotency_key="reaction-commit-after-crash",
        )

        self.assertEqual(retried, first)
        self.assertEqual(first.target_message_id, "message-trigger")
        self.assertEqual(first.reaction, "🎉")
        self.assertEqual(first.thread_id, "thread-project-x")
        self.assertEqual(
            len(
                [
                    event
                    for event in self.log.events("room-alpha")
                    if event.kind == "chat.reaction_committed"
                ]
            ),
            1,
        )

    def test_chat_gateway_rejects_unsupported_reaction(self) -> None:
        revalidation = self.prepare_reaction(0, reaction="🔥")
        self.clock.advance(timedelta(milliseconds=1))

        with self.assertRaisesRegex(InvalidChatTransition, "not supported"):
            self.chat.commit_reaction(
                "room-alpha",
                revalidation.task_id,
                idempotency_key="unsupported-reaction",
            )

    def test_crossed_generations_commit_in_completion_order(self) -> None:
        generation_a = self.prepare_generation(0)
        generation_b = self.prepare_generation(1)
        self.clock.advance(timedelta(seconds=1))
        self.chat.complete_generation(
            "room-alpha",
            generation_b.generation_id,
            text="B finished first.",
            claims=(OutputClaim("B finished first", OutputClaimKind.OPINION),),
            idempotency_key="complete-b",
        )
        self.clock.advance(timedelta(milliseconds=1))
        message_b = self.chat.commit_message(
            "room-alpha", generation_b.generation_id, idempotency_key="commit-b"
        )
        self.clock.advance(timedelta(seconds=1))
        self.chat.complete_generation(
            "room-alpha",
            generation_a.generation_id,
            text="A started earlier but finished later.",
            claims=(
                OutputClaim(
                    "A started earlier but finished later",
                    OutputClaimKind.OPINION,
                ),
            ),
            idempotency_key="complete-a",
        )
        self.clock.advance(timedelta(milliseconds=1))
        message_a = self.chat.commit_message(
            "room-alpha", generation_a.generation_id, idempotency_key="commit-a"
        )
        frozen_a = self.authoring.generation_context("room-alpha", generation_a.generation_id)

        self.assertLess(message_b.seq, message_a.seq)
        self.assertLess(generation_a.context_cutoff_seq, message_b.seq)
        self.assertNotIn(
            message_b.message_id,
            {
                event.payload.get("message_id")
                for event in frozen_a.events
                if event.kind == "chat.message_committed"
            },
        )

    def test_normative_reactive_trace_preserves_causal_order(self) -> None:
        generation = self.prepare_generation(0)
        self.clock.advance(timedelta(seconds=1))
        self.chat.complete_generation(
            "room-alpha",
            generation.generation_id,
            text="Version 2.1 was published, and the scheduler API looks useful.",
            claims=(
                OutputClaim(
                    "Version 2.1 was published",
                    OutputClaimKind.EXTERNAL_FACT,
                    "prov-1",
                ),
                OutputClaim(
                    "the scheduler API looks useful",
                    OutputClaimKind.OPINION,
                ),
            ),
            idempotency_key="complete-normative",
        )
        self.clock.advance(timedelta(milliseconds=1))
        message = self.chat.commit_message(
            "room-alpha",
            generation.generation_id,
            idempotency_key="commit-normative",
        )

        kinds = [event.kind for event in self.log.events("room-alpha")]
        expected_subsequence = [
            "scout_event.observed",
            "scout_event.normalized",
            "scout_event.queued",
            "chat.message_committed",
            "conductor.offer_created",
            "hermano.bid_recorded",
            "conductor.allocation_recorded",
            "scheduler.task_claimed",
            "hermano.revalidation_recorded",
            "generation.started",
            "generation.completed",
            "chat.message_committed",
        ]
        positions = []
        cursor = -1
        for kind in expected_subsequence:
            cursor = kinds.index(kind, cursor + 1)
            positions.append(cursor)
        self.assertEqual(positions, sorted(positions))

        bid = self.coordination.bids_for_offer("room-alpha", self.allocation.offer_id)[0]
        grant = self.allocation.grants[0]
        self.assertLess(
            self.coordination.get_offer("room-alpha", self.allocation.offer_id).created_at,
            bid.created_at,
        )
        self.assertLessEqual(bid.created_at, self.allocation.created_at)
        self.assertLessEqual(self.allocation.created_at, grant.granted_at)
        self.assertLessEqual(grant.granted_at, grant.task.scheduled_for)
        self.assertLessEqual(grant.task.scheduled_for, generation.started_at)
        self.assertLess(generation.started_at, message.emitted_at)


if __name__ == "__main__":
    unittest.main()
