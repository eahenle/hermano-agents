from __future__ import annotations

import json
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from hermano_agents import (
    DummySandboxRunner,
    RoomEvent,
    WireContract,
    WireContractViolation,
    export_synthetic_transcript_jsonl,
    load_dummy_scenario,
    load_wire_schema,
    validate_wire_document,
)

DATA_DIRECTORY = Path(__file__).parents[1] / "src" / "hermano_agents" / "data"


class WireContractTest(unittest.TestCase):
    def test_room_event_serialization_carries_and_validates_schema_version(self) -> None:
        event = RoomEvent(
            event_id="event-1",
            room_id="room-alpha",
            seq=1,
            kind="example.created",
            aggregate_id="aggregate-1",
            occurred_at=datetime(2026, 7, 25, 17, 0, tzinfo=timezone.utc),
            payload={"example": True},
            policy_version="policy-v1",
            consent_version="consent-v1",
            idempotency_key="example-1",
        )

        document = event.as_dict()

        self.assertEqual(document["schema_version"], "hermano.room-event.v1")
        validate_wire_document(document, WireContract.ROOM_EVENT_V1)

    def test_sandbox_export_is_a_versioned_wire_document(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-reactive-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            document = runner.run().as_dict(include_timeline=True)

        self.assertEqual(document["schema_version"], "hermano.sandbox-result.v1")
        self.assertTrue(
            all(
                event["schema_version"] == "hermano.room-event.v1" for event in document["timeline"]
            )
        )
        validate_wire_document(document, WireContract.SANDBOX_RESULT_V1)

    def test_wrong_version_and_unknown_fields_are_rejected(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            document = runner.run().as_dict()
        wrong_version = deepcopy(document)
        wrong_version["schema_version"] = "hermano.sandbox-result.v2"
        with self.assertRaisesRegex(WireContractViolation, "must equal"):
            validate_wire_document(
                wrong_version,
                WireContract.SANDBOX_RESULT_V1,
            )
        unknown_field = deepcopy(document)
        unknown_field["future_field"] = True
        with self.assertRaisesRegex(WireContractViolation, "unexpected fields"):
            validate_wire_document(
                unknown_field,
                WireContract.SANDBOX_RESULT_V1,
            )

    def test_synthetic_transcript_lines_have_a_strict_wire_contract(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-reactive-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()
        records = [
            json.loads(line)
            for line in export_synthetic_transcript_jsonl(result, scenario).splitlines()
        ]

        for record in records:
            validate_wire_document(
                record,
                WireContract.SYNTHETIC_TRANSCRIPT_TURN_V1,
            )
        invalid = deepcopy(records[0])
        invalid["kind"] = "typing_indicator"
        with self.assertRaisesRegex(WireContractViolation, "must be one of"):
            validate_wire_document(
                invalid,
                WireContract.SYNTHETIC_TRANSCRIPT_TURN_V1,
            )
        invalid_source = deepcopy(records[0])
        invalid_source["source_type"] = "discord_export"
        with self.assertRaisesRegex(WireContractViolation, "must be one of"):
            validate_wire_document(
                invalid_source,
                WireContract.SYNTHETIC_TRANSCRIPT_TURN_V1,
            )

    def test_packaged_contracts_declare_json_schema_2020_12(self) -> None:
        for contract in WireContract:
            schema = load_wire_schema(contract)
            self.assertEqual(
                schema["$schema"],
                "https://json-schema.org/draft/2020-12/schema",
            )
            self.assertTrue(schema["$id"].endswith(contract.value))


if __name__ == "__main__":
    unittest.main()
