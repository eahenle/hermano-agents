"""Command-line entry point for the fictional dummy sandbox."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from pathlib import Path

from hermano_agents.sandbox import DummySandboxRunner, load_dummy_scenario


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
    arguments = parser.parse_args(argv)
    scenario = load_dummy_scenario(arguments.config)
    with DummySandboxRunner(scenario) as runner:
        result = runner.run()
    print(json.dumps(result.as_dict(include_timeline=arguments.timeline), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
