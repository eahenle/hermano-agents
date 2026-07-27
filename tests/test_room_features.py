from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from policy_helpers import configured_policy

from hermano_agents import (
    ConfiguredDelaySampler,
    CoordinationService,
    DummySandboxRunner,
    FakeClock,
    InvalidCoordinationDecision,
    RoomFeatureService,
    RoomGateConfig,
    RoomGateService,
    SQLiteRoomEventLog,
    load_dummy_scenario,
)

START = datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc)
DATA_DIRECTORY = Path(__file__).parents[1] / "src" / "hermano_agents" / "data"


class RoomFeatureProjectionTest(unittest.TestCase):
    def test_completed_reactive_sandbox_rebuilds_idle_room_features(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-reactive-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()
            features = RoomFeatureService(runner.event_log, runner.clock).project(scenario.room_id)

        self.assertEqual(features.through_seq, 32)
        self.assertEqual(features.recent_message_count, 6)
        self.assertEqual(features.recent_reaction_count, 1)
        self.assertEqual(features.pending_offer_count, 0)
        self.assertEqual(features.active_task_count, 0)
        self.assertEqual(features.in_flight_generation_count, 0)
        self.assertEqual(features.last_activity_at, result.reactions[-1].emitted_at)

    def test_substantive_gate_is_enforced_before_offer_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            log = SQLiteRoomEventLog(Path(temporary_directory) / "events.sqlite3")
            try:
                clock = FakeClock(START)
                policy = configured_policy(
                    log,
                    clock,
                    participant_ids=("hermano-ana",),
                )
                gate = RoomGateService(
                    log,
                    clock,
                    config=RoomGateConfig(maximum_pending_offers=0),
                )
                coordination = CoordinationService(
                    log,
                    clock,
                    policy_version="policy-v1",
                    consent_version="consent-v1",
                    delay_sampler=ConfiguredDelaySampler(0, 0, "gate-test"),
                    room_gate=gate,
                    policy_registry=policy,
                )
                log.append(
                    event_id="trigger-log",
                    room_id="room-alpha",
                    kind="chat.message_committed",
                    aggregate_id="human-input",
                    occurred_at=clock.now(),
                    payload={
                        "message_id": "trigger-message",
                        "generation_id": "human-input:trigger-message",
                        "hermano_id": "human-riley",
                        "text": "Anyone want to respond?",
                        "claims": [],
                        "emitted_at": clock.now().isoformat(),
                        "outbox_key": "ingress:trigger-message",
                        "thread_id": "thread-alpha",
                    },
                    policy_version="policy-v1",
                    consent_version="consent-v1",
                    idempotency_key="trigger-message",
                )
                clock.advance(timedelta(seconds=1))

                with self.assertRaisesRegex(
                    InvalidCoordinationDecision,
                    "PENDING_OFFER_CAPACITY_EXHAUSTED",
                ):
                    coordination.create_reactive_offer(
                        "room-alpha",
                        trigger_message_id="trigger-message",
                        thread_id="thread-alpha",
                        recipient_ids=("hermano-ana",),
                        bid_window=timedelta(seconds=5),
                        cooldown=timedelta(minutes=5),
                        room_gate_reason_codes=("DIRECT_QUESTION",),
                        idempotency_key="blocked-offer",
                    )
            finally:
                log.close()

    def test_gate_assessments_are_persisted_with_offers_and_allocations(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()

        offer = next(event for event in result.events if event.kind == "conductor.offer_created")
        allocation = next(
            event for event in result.events if event.kind == "conductor.allocation_recorded"
        )
        self.assertTrue(offer.payload["room_gate_assessment"]["allowed"])
        self.assertEqual(
            offer.payload["room_gate_assessment"]["features"]["through_seq"],
            offer.seq - 1,
        )
        self.assertTrue(allocation.payload["allocation_gate_assessment"]["allowed"])
        self.assertEqual(
            allocation.payload["allocation_gate_assessment"]["activity_since_context"],
            0,
        )


if __name__ == "__main__":
    unittest.main()
