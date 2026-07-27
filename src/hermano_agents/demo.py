"""Command-line entry point for the fictional dummy sandbox."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from hermano_agents.codex_model import (
    CodexModelConfig,
    CodexPersonaModel,
    CodexStructuredClient,
)
from hermano_agents.replay import CausalReplayService
from hermano_agents.sandbox import (
    DummySandboxRunner,
    export_synthetic_transcript_jsonl,
    load_dummy_scenario,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).with_name("data") / "dummy-sandbox.json",
        help="fictional sandbox scenario JSON",
    )
    parser.add_argument(
        "--timeline",
        action="store_true",
        help="include the full causal event timeline",
    )
    output_group = parser.add_mutually_exclusive_group()
    output_group.add_argument(
        "--replay-jsonl",
        action="store_true",
        help="emit causal agent replay episodes as JSONL instead of sandbox JSON",
    )
    output_group.add_argument(
        "--transcript-jsonl",
        action="store_true",
        help="emit clean fictional chat turns as JSONL instead of sandbox JSON",
    )
    parser.add_argument(
        "--provider",
        choices=("dummy", "codex"),
        default="dummy",
        help="persona inference provider; codex performs live model calls",
    )
    parser.add_argument(
        "--model",
        default="gpt-5.6-terra",
        help="Codex model used when --provider codex",
    )
    parser.add_argument(
        "--reasoning-effort",
        default="medium",
        choices=("none", "minimal", "low", "medium", "high", "xhigh"),
        help="Codex reasoning effort used when --provider codex",
    )
    arguments = parser.parse_args(argv)
    scenario = load_dummy_scenario(arguments.config)
    model_factory = None
    if arguments.provider == "codex":
        config = CodexModelConfig(
            model=arguments.model,
            reasoning_effort=arguments.reasoning_effort,
        )
        client = CodexStructuredClient(config)
        model_factory = partial(
            CodexPersonaModel,
            client=client,
            model_version=config.model,
        )
    with DummySandboxRunner(scenario, model_factory=model_factory) as runner:
        result = runner.run()
        replay_jsonl = CausalReplayService(runner.event_log).export_jsonl(scenario.room_id)
    if arguments.replay_jsonl:
        print(replay_jsonl)
        return 0
    if arguments.transcript_jsonl:
        print(
            export_synthetic_transcript_jsonl(
                result,
                scenario,
                source_type=(
                    "hermano_generated"
                    if arguments.provider == "codex"
                    else "deterministic_fixture"
                ),
            )
        )
        return 0
    print(json.dumps(result.as_dict(include_timeline=arguments.timeline), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
