from __future__ import annotations

import unittest
from pathlib import Path

from hermano_agents import DummySandboxRunner, build_playback, load_dummy_scenario

SCENARIO_PATH = Path(__file__).parents[1] / "src" / "hermano_agents" / "data" / "dummy-sandbox.json"
REACTIVE_SCENARIO_PATH = (
    Path(__file__).parents[1] / "src" / "hermano_agents" / "data" / "dummy-reactive-sandbox.json"
)


class PlaybackProjectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scenario = load_dummy_scenario(SCENARIO_PATH)
        with DummySandboxRunner(self.scenario) as runner:
            self.playback = build_playback(runner.run(), self.scenario)

    def test_messages_appear_only_after_their_commit_sequence(self) -> None:
        message_seq = self.playback.messages[0].seq
        self.assertEqual(self.playback.visible_messages(message_seq - 1), ())
        self.assertEqual(
            [message.display_name for message in self.playback.visible_messages(message_seq)],
            ["Ana"],
        )

    def test_system_events_are_translated_to_plain_language(self) -> None:
        headlines = [event.headline for event in self.playback.events]

        self.assertIn("Ben sits this one out", headlines)
        self.assertIn("Conductor allocated the floor", headlines)
        self.assertIn("Ana started composing", headlines)
        self.assertIn("Ana's message appeared", headlines)
        offer = next(
            event for event in self.playback.events if event.kind == "conductor.offer_created"
        )
        allocation = next(
            event for event in self.playback.events if event.kind == "conductor.allocation_recorded"
        )
        self.assertIn("room gate observed 0 recent chat activities", offer.detail)
        self.assertIn("light gate saw 0 active authoring tasks", allocation.detail)

    def test_participant_projection_separates_pass_from_silence(self) -> None:
        participants = {
            participant.display_name: participant for participant in self.playback.participants
        }

        self.assertEqual(participants["Ben"].decision, "pass")
        self.assertEqual(participants["Ben"].message_count, 0)
        self.assertEqual(participants["Ana"].message_count, 1)
        self.assertTrue(participants["Ana"].granted)
        self.assertEqual(participants["Cam"].decision, "bid")
        self.assertFalse(participants["Cam"].granted)
        self.assertEqual(participants["Cam"].message_count, 0)

    def test_message_provenance_is_preserved(self) -> None:
        self.assertTrue(
            all(
                message.provenance_ids == ("prov_dummy_release",)
                for message in self.playback.messages
            )
        )

    def test_reactive_playback_preserves_human_trigger_and_two_authors(self) -> None:
        scenario = load_dummy_scenario(REACTIVE_SCENARIO_PATH)
        with DummySandboxRunner(scenario) as runner:
            playback = build_playback(runner.run(), scenario)

        self.assertEqual(playback.offer_kind, "reactive")
        self.assertEqual(playback.thread_id, "thread_scheduler")
        self.assertEqual(
            [message.display_name for message in playback.messages],
            ["Riley", "Cam", "Ana", "Riley", "Ana", "Riley"],
        )
        self.assertEqual(
            [message.reply_to_display_name for message in playback.messages],
            [None, "Riley", "Riley", "Ana", "Riley", "Ana"],
        )
        self.assertTrue(
            all(message.thread_id == "thread_scheduler" for message in playback.messages)
        )
        granted = {
            participant.display_name for participant in playback.participants if participant.granted
        }
        self.assertEqual(granted, {"Ana", "Cam"})
        self.assertIn(
            "Riley asked the room",
            [event.headline for event in playback.events],
        )
        self.assertIn(
            "Riley continued the thread",
            [event.headline for event in playback.events],
        )
        self.assertEqual(playback.maximum_seq, 32)
        self.assertEqual(playback.visible_reactions(31), ())
        self.assertEqual(
            [
                (
                    reaction.display_name,
                    reaction.target_message_id,
                    reaction.reaction,
                )
                for reaction in playback.visible_reactions(32)
            ],
            [("Cam", "message_riley_closing", "🎉")],
        )
        self.assertEqual(playback.events[-1].headline, "Cam reacted 🎉")


if __name__ == "__main__":
    unittest.main()
