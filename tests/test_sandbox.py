from __future__ import annotations

import json
import unittest
from pathlib import Path

from hermano_agents import (
    BidDecision,
    DummyPersona,
    DummyPersonaModel,
    DummySandboxRunner,
    export_synthetic_transcript_jsonl,
    load_dummy_scenario,
)

SCENARIO_PATH = Path(__file__).parents[1] / "src" / "hermano_agents" / "data" / "dummy-sandbox.json"
REACTIVE_SCENARIO_PATH = (
    Path(__file__).parents[1] / "src" / "hermano_agents" / "data" / "dummy-reactive-sandbox.json"
)


class DummySandboxTest(unittest.TestCase):
    def test_scenario_requires_explicit_dummy_consent(self) -> None:
        with self.assertRaisesRegex(ValueError, "explicitly consented"):
            DummyPersona(
                hermano_id="hermano-no",
                display_name="No",
                interest_keywords=("systems",),
                bid_strength=0.5,
                voice_prefix="No:",
                consented=False,
            )

    def test_dummy_model_owns_bidding_and_streamed_voice(self) -> None:
        scenario = load_dummy_scenario(SCENARIO_PATH)
        ana = next(persona for persona in scenario.personas if persona.hermano_id == "hermano_ana")
        ben = next(persona for persona in scenario.personas if persona.hermano_id == "hermano_ben")

        self.assertEqual(
            DummyPersonaModel(ana).decide_bid(scenario.observation).decision,
            BidDecision.BID,
        )
        self.assertEqual(
            DummyPersonaModel(ben).decide_bid(scenario.observation).decision,
            BidDecision.PASS,
        )
        draft = DummyPersonaModel(ana).stream_speech(scenario.observation)
        self.assertGreater(len(draft.chunks), 1)
        self.assertTrue(draft.text.startswith("Ana here—"))

    def test_runner_uses_one_strongest_new_thread_initiator(self) -> None:
        scenario = load_dummy_scenario(SCENARIO_PATH)
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()

        decisions = {bid.hermano_id: bid.decision for bid in result.bids}
        self.assertEqual(decisions["hermano_ben"], BidDecision.PASS)
        self.assertEqual(len(result.messages), 1)
        self.assertEqual(result.messages[0].hermano_id, "hermano_ana")
        self.assertTrue(
            all(
                claim.provenance_id == "prov_dummy_release"
                for message in result.messages
                for claim in message.claims
                if claim.provenance_id is not None
            )
        )

        started = [
            event.payload["hermano_id"]
            for event in result.events
            if event.kind == "generation.started"
        ]
        self.assertEqual(started, ["hermano_ana"])
        first_message_seq = result.messages[0].seq
        self.assertTrue(
            all(
                event.payload["context_cutoff_seq"] < first_message_seq
                for event in result.events
                if event.kind == "generation.started"
            )
        )

    def test_timeline_export_is_json_ready(self) -> None:
        scenario = load_dummy_scenario(SCENARIO_PATH)
        with DummySandboxRunner(scenario) as runner:
            exported = runner.run().as_dict(include_timeline=True)

        self.assertIn("timeline", exported)
        self.assertEqual(exported["event_count"], len(exported["timeline"]))

    def test_clean_transcript_export_is_explicitly_fictional(self) -> None:
        scenario = load_dummy_scenario(REACTIVE_SCENARIO_PATH)
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()
        records = [
            json.loads(line)
            for line in export_synthetic_transcript_jsonl(result, scenario).splitlines()
        ]

        self.assertEqual(len(records), len(result.messages) + len(result.reactions))
        self.assertEqual(
            [record["seq"] for record in records], sorted(record["seq"] for record in records)
        )
        self.assertTrue(all(record["mode"] == "fictional_sandbox" for record in records))
        self.assertTrue(all(record["source_type"] == "deterministic_fixture" for record in records))
        self.assertEqual(records[0]["author_name"], "Riley")
        self.assertEqual(records[-1]["kind"], "reaction")

    def test_reactive_runner_allows_crossed_thread_replies(self) -> None:
        scenario = load_dummy_scenario(REACTIVE_SCENARIO_PATH)
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()

        self.assertEqual(
            [(message.seq, message.hermano_id) for message in result.messages],
            [
                (1, "human_riley"),
                (14, "hermano_cam"),
                (16, "hermano_ana"),
                (17, "human_riley"),
                (25, "hermano_ana"),
                (26, "human_riley"),
            ],
        )
        starts = [event for event in result.events if event.kind == "generation.started"]
        self.assertEqual(
            [event.payload["hermano_id"] for event in starts],
            ["hermano_ana", "hermano_cam", "hermano_ana"],
        )
        self.assertLess(starts[0].seq, starts[1].seq)
        self.assertLess(result.messages[1].seq, result.messages[2].seq)
        self.assertTrue(
            all(
                event.payload["context_cutoff_seq"] < result.messages[1].seq for event in starts[:2]
            )
        )
        agent_messages = [
            message for message in result.messages if message.hermano_id != "human_riley"
        ]
        self.assertTrue(
            all("Version 2.1 was published" not in message.text for message in agent_messages)
        )
        self.assertIn("retries cannot duplicate work", result.messages[4].text)
        self.assertTrue(result.messages[-1].text.endswith("Thanks."))
        self.assertEqual(len(result.events), 32)
        self.assertEqual(
            [
                (
                    reaction.seq,
                    reaction.hermano_id,
                    reaction.target_message_id,
                    reaction.reaction,
                )
                for reaction in result.reactions
            ],
            [(32, "hermano_cam", "message_riley_closing", "🎉")],
        )


if __name__ == "__main__":
    unittest.main()
