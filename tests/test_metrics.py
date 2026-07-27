from __future__ import annotations

import unittest
from pathlib import Path

from hermano_agents import DummySandboxRunner, RoomMetricsService, load_dummy_scenario

DATA_DIRECTORY = Path(__file__).parents[1] / "src" / "hermano_agents" / "data"


class RoomMetricsServiceTest(unittest.TestCase):
    def test_reactive_metrics_capture_crossing_and_reaction(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-reactive-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            runner.run()
            metrics = RoomMetricsService(runner.event_log).project(scenario.room_id)

        self.assertEqual(
            (
                metrics.offer_count,
                metrics.grant_count,
                metrics.message_count,
                metrics.reaction_count,
                metrics.crossed_completion_count,
            ),
            (3, 4, 6, 1, 1),
        )
        participants = {participant.hermano_id: participant for participant in metrics.participants}
        self.assertEqual(participants["hermano_ana"].offers_received, 2)
        self.assertEqual(participants["hermano_ana"].messages, 2)
        self.assertEqual(participants["hermano_cam"].offers_received, 2)
        self.assertEqual(participants["hermano_cam"].reactions, 1)
        self.assertEqual(participants["hermano_ben"].passes, 1)
        self.assertEqual(participants["human_riley"].messages, 3)

    def test_new_topic_metrics_preserve_single_initiator(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            runner.run()
            metrics = RoomMetricsService(runner.event_log).project(scenario.room_id)

        participants = {participant.hermano_id: participant for participant in metrics.participants}
        self.assertEqual(metrics.new_thread_offer_count, 1)
        self.assertEqual(metrics.reactive_offer_count, 0)
        self.assertEqual(metrics.grant_count, 1)
        self.assertEqual(metrics.crossed_completion_count, 0)
        self.assertEqual(participants["hermano_ana"].grants, 1)
        self.assertEqual(participants["hermano_cam"].grants, 0)


if __name__ == "__main__":
    unittest.main()
