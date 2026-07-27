from __future__ import annotations

import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from hermano_agents import WireContract, WireContractViolation, validate_wire_document
from hermano_agents.samsum import (
    export_reference_jsonl,
    load_local_samsum,
    parse_samsum_dialogue,
    three_speaker_conversations,
)


class SamsumLoaderTest(unittest.TestCase):
    def test_exactly_three_speakers_are_selected(self) -> None:
        records = (
            {
                "id": "three",
                "dialogue": (
                    "Ari: Want to test the prototype?\n"
                    "Bo: Yes, after lunch.\n"
                    "Cy: I can bring the checklist.\n"
                    "Ari: Great."
                ),
                "summary": "The group plans a prototype test.",
            },
            {
                "id": "two",
                "dialogue": "Ari: Ready?\nBo: Ready.",
                "summary": "Two people are ready.",
            },
            {
                "id": "four",
                "dialogue": "Ari: A\nBo: B\nCy: C\nDee: D",
                "summary": "Four people speak.",
            },
        )

        conversations = three_speaker_conversations(records)

        self.assertEqual([item.conversation_id for item in conversations], ["three"])
        self.assertEqual(conversations[0].speakers, ("Ari", "Bo", "Cy"))
        self.assertEqual(len(conversations[0].turns), 4)

    def test_wrapped_lines_continue_the_prior_turn(self) -> None:
        turns = parse_samsum_dialogue(
            "Ari: This message wraps\nonto another line\nBo: Got it\nCy: Same"
        )

        self.assertEqual(turns[0].text, "This message wraps onto another line")
        self.assertEqual(turns[-1].speaker, "Cy")

    def test_reference_export_is_strict_and_source_labeled(self) -> None:
        conversation = three_speaker_conversations(
            (
                {
                    "id": "reference-1",
                    "dialogue": "Ari: One\nBo: Two\nCy: Three",
                    "summary": "A short constructed exchange.",
                },
            )
        )[0]

        document = json.loads(export_reference_jsonl((conversation,)))

        self.assertEqual(document["source_dataset"], "samsum")
        self.assertEqual(document["source_type"], "human_constructed_fiction")
        self.assertEqual(document["speaker_count"], 3)
        validate_wire_document(document, WireContract.REFERENCE_CONVERSATION_V1)

        invalid = deepcopy(document)
        invalid["speakers"] = ["Ari", "Bo", "Bo"]
        with self.assertRaisesRegex(WireContractViolation, "unique items"):
            validate_wire_document(invalid, WireContract.REFERENCE_CONVERSATION_V1)

    def test_local_json_and_jsonl_inputs_are_supported(self) -> None:
        records = [
            {
                "id": "one",
                "dialogue": "A: Hi\nB: Hello\nC: Hey",
                "summary": "",
            }
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            json_path = root / "samsum.json"
            jsonl_path = root / "samsum.jsonl"
            json_path.write_text(json.dumps(records), encoding="utf-8")
            jsonl_path.write_text(f"{json.dumps(records[0])}\n", encoding="utf-8")

            self.assertEqual(load_local_samsum(json_path), tuple(records))
            self.assertEqual(load_local_samsum(jsonl_path), tuple(records))

    def test_unparseable_first_line_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "unparseable continuation"):
            parse_samsum_dialogue("No speaker marker here")


if __name__ == "__main__":
    unittest.main()
