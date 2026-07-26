# HermanoAgents

HermanoAgents is a wall-clock-driven, multi-party group-chat simulation system.
Its design separates observation of external events, group-level floor management,
and participant-owned decisions and language.

Implementation has started with the deterministic V1 foundation:

- a transactional, append-only SQLite room log with per-room causal sequencing;
- immutable, content-hashed room snapshots;
- idempotent state transitions scoped to consent and policy versions;
- validated, provenance-bearing Scout observations;
- replayable Scout-event expiry, deferral, queue, and offer transitions;
- substantive offers and independent bids/passes, with one strongest-bidder
  grant for new topics and bounded multi-grants for reactive turns;
- independently sampled durable pre-authoring delays and recoverable task leases;
- fresh-read revalidation with pass and withdrawal as successful outcomes;
- immutable authorship cutoffs and prompt hashes before inference;
- a provenance-gated generation outbox and effectively-once message commits; and
- deterministic new-topic and reactive-thread sandboxes, including crossed
  generations and commit-order sequencing;
- stable thread and reply targets on committed messages, with projections that
  rebuild from the durable room log.

The standalone [technical design](docs/technical-design.md) remains the normative
source for architecture, state and timing semantics, model alternatives, safety
requirements, evaluation, and V1 scope.

See [implementation status](docs/implementation-status.md) for the exact shipped
boundary and the remaining V1 work.

## Development

The core supports Python 3.10 or newer and has no runtime dependencies.

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
ruff check .
```

Run the explicitly fictional, consented dummy sandbox:

```sh
PYTHONPATH=src python3 -m hermano_agents.demo
```

Add `--timeline` to include the complete causal event log in the JSON output.
To run the ongoing-thread case from the terminal:

```sh
PYTHONPATH=src python3 -m hermano_agents.demo \
  --config src/hermano_agents/data/dummy-reactive-sandbox.json
```

For a Discord-style visual playback:

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[ui]'
./run-ui
```

Use the playback-case control to compare the two floor policies: a totally new
topic gives the strongest bidder the only initiating grant, while an established
thread can give multiple respondents independent grants. The slider reveals each
conversation one causal event at a time. The plain-English system activity panel
explains bids, passes, grants, delays, revalidation, composition, and message
delivery; raw technical records remain available in nested expanders.

The UI development extra includes a filesystem watcher, and the checked-in
Streamlit configuration reruns connected sessions when source files change.
