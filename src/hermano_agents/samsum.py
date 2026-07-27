"""Load the exactly-three-speaker subset of the fictional SAMSum corpus."""

from __future__ import annotations

import argparse
import csv
import io
import json
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hermano_agents.wire import (
    REFERENCE_CONVERSATION_WIRE_VERSION,
    WireContract,
    validate_wire_document,
)

SAMSUM_DATASET_ID = "knkarthick/samsum"
SAMSUM_CSV_URL = "https://huggingface.co/datasets/knkarthick/samsum/resolve/main/{split}.csv"


@dataclass(frozen=True)
class SamsumTurn:
    turn_index: int
    speaker: str
    text: str

    def __post_init__(self) -> None:
        if self.turn_index < 0:
            raise ValueError("SAMSum turn index must not be negative")
        if not self.speaker.strip() or not self.text.strip():
            raise ValueError("SAMSum speaker and text must not be blank")

    def as_dict(self) -> dict[str, Any]:
        return {
            "turn_index": self.turn_index,
            "speaker": self.speaker,
            "text": self.text,
        }


@dataclass(frozen=True)
class SamsumConversation:
    conversation_id: str
    summary: str
    turns: tuple[SamsumTurn, ...]

    def __post_init__(self) -> None:
        if not self.conversation_id.strip():
            raise ValueError("SAMSum conversation ID must not be blank")
        if not self.turns:
            raise ValueError("SAMSum conversation must contain turns")
        if len(self.speakers) != 3:
            raise ValueError("SAMSum reference conversations must have exactly three speakers")

    @property
    def speakers(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(turn.speaker for turn in self.turns))

    def as_dict(self) -> dict[str, Any]:
        document = {
            "schema_version": REFERENCE_CONVERSATION_WIRE_VERSION,
            "source_dataset": "samsum",
            "source_type": "human_constructed_fiction",
            "conversation_id": self.conversation_id,
            "summary": self.summary,
            "speaker_count": 3,
            "speakers": list(self.speakers),
            "turns": [turn.as_dict() for turn in self.turns],
        }
        validate_wire_document(document, WireContract.REFERENCE_CONVERSATION_V1)
        return document


def parse_samsum_dialogue(dialogue: str) -> tuple[SamsumTurn, ...]:
    pending: list[tuple[str, str]] = []
    for raw_line in dialogue.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        speaker, separator, text = line.partition(":")
        if separator and speaker.strip() and text.strip():
            pending.append((speaker.strip(), text.strip()))
            continue
        if not pending:
            raise ValueError("SAMSum dialogue begins with an unparseable continuation")
        prior_speaker, prior_text = pending[-1]
        pending[-1] = (prior_speaker, f"{prior_text} {line}")
    if not pending:
        raise ValueError("SAMSum dialogue contains no turns")
    return tuple(
        SamsumTurn(turn_index=index, speaker=speaker, text=text)
        for index, (speaker, text) in enumerate(pending)
    )


def three_speaker_conversations(
    records: Iterable[Mapping[str, Any]],
) -> tuple[SamsumConversation, ...]:
    conversations: list[SamsumConversation] = []
    for index, record in enumerate(records):
        dialogue = record.get("dialogue")
        if not isinstance(dialogue, str) or not dialogue.strip():
            raise ValueError(f"SAMSum record {index} has no dialogue")
        turns = parse_samsum_dialogue(dialogue)
        if len({turn.speaker for turn in turns}) != 3:
            continue
        identifier = record.get("id", f"samsum-{index}")
        summary = record.get("summary", "")
        if not isinstance(identifier, str) or not identifier.strip():
            raise ValueError(f"SAMSum record {index} has an invalid ID")
        if not isinstance(summary, str):
            raise ValueError(f"SAMSum record {index} has an invalid summary")
        conversations.append(
            SamsumConversation(
                conversation_id=identifier,
                summary=summary,
                turns=turns,
            )
        )
    return tuple(conversations)


def load_local_samsum(path: str | Path) -> tuple[Mapping[str, Any], ...]:
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    if source.suffix.casefold() == ".jsonl":
        values = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        decoded = json.loads(text)
        values = decoded if isinstance(decoded, list) else [decoded]
    if not all(isinstance(value, Mapping) for value in values):
        raise ValueError("SAMSum input must contain JSON objects")
    return tuple(values)


def load_huggingface_samsum(split: str) -> tuple[Mapping[str, Any], ...]:
    if split not in {"train", "validation", "test"}:
        raise ValueError("unsupported SAMSum split")
    try:
        completed = subprocess.run(
            ["curl", "-fsSL", SAMSUM_CSV_URL.format(split=split)],
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"could not download the SAMSum {split} split: {error}") from error
    if completed.returncode:
        raise RuntimeError(
            f"could not download the SAMSum {split} split: {completed.stderr.strip()}"
        )
    return _decode_samsum_csv(completed.stdout)


def _decode_samsum_csv(text: str) -> tuple[Mapping[str, Any], ...]:
    records = tuple(dict(record) for record in csv.DictReader(io.StringIO(text)))
    if not records:
        raise ValueError("SAMSum CSV contains no records")
    required = {"id", "dialogue", "summary"}
    if not required.issubset(records[0]):
        raise ValueError("SAMSum CSV is missing required columns")
    return records


def export_reference_jsonl(conversations: Iterable[SamsumConversation]) -> str:
    return "\n".join(
        json.dumps(conversation.as_dict(), sort_keys=True, ensure_ascii=False)
        for conversation in conversations
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input",
        type=Path,
        help="local SAMSum JSON or JSONL; omit to load from Hugging Face",
    )
    parser.add_argument(
        "--split",
        choices=("train", "validation", "test"),
        default="train",
        help="Hugging Face split used when --input is omitted",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="write JSONL here instead of stdout",
    )
    parser.add_argument(
        "--limit",
        type=int,
        help="export at most this many selected conversations",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="print selection counts without exporting conversations",
    )
    arguments = parser.parse_args(argv)
    if arguments.limit is not None and arguments.limit <= 0:
        parser.error("--limit must be positive")
    records = (
        load_local_samsum(arguments.input)
        if arguments.input
        else load_huggingface_samsum(arguments.split)
    )
    conversations = three_speaker_conversations(records)
    if arguments.stats:
        print(
            json.dumps(
                {
                    "source_dataset": "samsum",
                    "split": arguments.split if not arguments.input else "local",
                    "records": len(records),
                    "exactly_three_speakers": len(conversations),
                },
                sort_keys=True,
            )
        )
        return 0
    if arguments.limit is not None:
        conversations = conversations[: arguments.limit]
    output = export_reference_jsonl(conversations)
    if arguments.output:
        arguments.output.write_text(f"{output}\n" if output else "", encoding="utf-8")
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
