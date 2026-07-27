from __future__ import annotations

import tempfile
import unittest
from functools import partial
from pathlib import Path
from typing import Any

from hermano_agents import (
    BidDecision,
    CodexInvocationError,
    CodexModelConfig,
    CodexPersonaModel,
    CodexStructuredClient,
    DummySandboxRunner,
    load_dummy_scenario,
)

SCENARIO_PATH = Path(__file__).parents[1] / "src" / "hermano_agents" / "data" / "dummy-sandbox.json"


class FakeStructuredClient:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        if "TASK: bid on a totally new topic" in prompt:
            if '"display_name": "Ana"' in prompt:
                return {
                    "decision": "bid",
                    "strength": 0.84,
                    "coarse_intent": "suggest a small scheduler experiment",
                    "reason_codes": ["subject interest"],
                }
            if '"display_name": "Cam"' in prompt:
                return {
                    "decision": "bid",
                    "strength": 0.72,
                    "coarse_intent": "ask about release edge cases",
                    "reason_codes": ["subject interest"],
                }
            return {
                "decision": "pass",
                "strength": 0,
                "coarse_intent": "",
                "reason_codes": ["low interest"],
            }
        if "TASK: revalidate whether to speak" in prompt:
            return {"speak": True, "reason_codes": ["still relevant"]}
        if "TASK: write the opinion portion" in prompt:
            return {
                "text": (
                    '{"opinion":"Ana here— A tiny retryable job seems like '
                    'the right first experiment."}'
                )
            }
        raise AssertionError(f"unexpected prompt: {prompt}")


class CodexPersonaModelTest(unittest.TestCase):
    def test_default_command_is_ephemeral_isolated_and_medium_terra(self) -> None:
        client = CodexStructuredClient()
        with tempfile.TemporaryDirectory() as directory:
            command = client.command(
                schema_path=Path(directory) / "schema.json",
                output_path=Path(directory) / "result.json",
            )

        self.assertIn("gpt-5.6-terra", command)
        self.assertIn('model_reasoning_effort="medium"', command)
        self.assertIn("--ephemeral", command)
        self.assertNotIn("--ignore-user-config", command)
        self.assertIn("--ignore-rules", command)
        self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
        self.assertEqual(command[-1], "-")

    def test_config_rejects_unknown_reasoning_effort(self) -> None:
        with self.assertRaisesRegex(ValueError, "unsupported"):
            CodexModelConfig(reasoning_effort="maximum")

    def test_model_normalizes_typed_bid_without_exposing_reasoning(self) -> None:
        scenario = load_dummy_scenario(SCENARIO_PATH)
        ana = scenario.personas[0]
        client = FakeStructuredClient()
        output = CodexPersonaModel(ana, client).decide_bid(scenario.observation)

        self.assertEqual(output.decision, BidDecision.BID)
        self.assertEqual(output.reason_codes, ("SUBJECT_INTEREST",))
        self.assertEqual(output.strength, 0.84)
        self.assertNotIn("chain of thought", client.prompts[0].lower())
        self.assertIn("Do not reveal hidden reasoning", client.prompts[0])

    def test_model_rejects_out_of_range_bid(self) -> None:
        class InvalidClient:
            def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
                return {
                    "decision": "bid",
                    "strength": 2,
                    "coarse_intent": "speak",
                    "reason_codes": ["interest"],
                }

        scenario = load_dummy_scenario(SCENARIO_PATH)
        with self.assertRaisesRegex(CodexInvocationError, "between zero and one"):
            CodexPersonaModel(scenario.personas[0], InvalidClient()).decide_bid(
                scenario.observation
            )

    def test_codex_models_preserve_single_initiator_new_topic_rule(self) -> None:
        scenario = load_dummy_scenario(SCENARIO_PATH)
        client = FakeStructuredClient()
        factory = partial(
            CodexPersonaModel,
            client=client,
            model_version="gpt-5.6-terra",
        )
        with DummySandboxRunner(scenario, model_factory=factory) as runner:
            result = runner.run()

        self.assertEqual(len(result.messages), 1)
        self.assertEqual(result.messages[0].hermano_id, "hermano_ana")
        self.assertEqual(
            result.messages[0].text,
            (
                "Ana here— Version 2.1 was published. "
                "A tiny retryable job seems like the right first experiment."
            ),
        )
        self.assertEqual(
            [claim.provenance_id for claim in result.messages[0].claims],
            ["prov_dummy_release", None],
        )


if __name__ == "__main__":
    unittest.main()
