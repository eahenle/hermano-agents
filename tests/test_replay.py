from __future__ import annotations

import json
import unittest
from pathlib import Path

from hermano_agents import (
    CausalReplayService,
    DummySandboxRunner,
    WireContract,
    load_dummy_scenario,
    validate_wire_document,
)

DATA_DIRECTORY = Path(__file__).parents[1] / "src" / "hermano_agents" / "data"


class CausalReplayServiceTest(unittest.TestCase):
    def test_reactive_replay_uses_frozen_contexts_without_future_events(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-reactive-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()
            episodes = CausalReplayService(runner.event_log).episodes(scenario.room_id)

        self.assertEqual(
            [(episode.action, episode.hermano_id) for episode in episodes],
            [
                ("message", "hermano_cam"),
                ("message", "hermano_ana"),
                ("message", "hermano_ana"),
                ("reaction", "hermano_cam"),
            ],
        )
        for episode in episodes:
            self.assertLess(episode.context_cutoff_seq, episode.outcome_seq)
            self.assertTrue(
                all(event.seq <= episode.context_cutoff_seq for event in episode.context_events)
            )

        first_cam, first_ana = episodes[:2]
        self.assertNotIn(
            result.messages[1].message_id,
            {
                event.payload.get("message_id")
                for event in first_ana.context_events
                if event.kind == "chat.message_committed"
            },
        )
        self.assertNotIn(
            result.messages[2].message_id,
            {
                event.payload.get("message_id")
                for event in first_cam.context_events
                if event.kind == "chat.message_committed"
            },
        )
        reaction = episodes[-1]
        self.assertEqual(reaction.target_message_id, "message_riley_closing")
        self.assertEqual(reaction.output, "🎉")
        self.assertEqual(reaction.context_cutoff_seq, 30)

    def test_jsonl_export_is_versioned_and_schema_valid(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            runner.run()
            exported = CausalReplayService(runner.event_log).export_jsonl(scenario.room_id)

        documents = [json.loads(line) for line in exported.splitlines()]
        self.assertEqual(len(documents), 1)
        self.assertEqual(documents[0]["schema_version"], "hermano.replay-episode.v1")
        self.assertEqual(documents[0]["action"], "message")
        validate_wire_document(documents[0], WireContract.REPLAY_EPISODE_V1)


if __name__ == "__main__":
    unittest.main()
