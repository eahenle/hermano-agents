# HermanoAgents

HermanoAgents is a wall-clock-driven, multi-party group-chat simulation system.
Its design separates observation of external events, group-level floor management,
and participant-owned decisions and language.

Implementation has started with the deterministic V1 foundation:

- a transactional, append-only SQLite room log with per-room causal sequencing;
- transactional, recorded SQLite migrations with legacy event-log upgrades;
- versioned JSON Schema contracts for durable events and sandbox exports;
- durable, default-deny participant consent and source authorization with
  purpose/sensitivity scopes, expiry, revocation, and in-flight draft discard;
- a default-deny personal claim ledger with exact claim/provenance matching;
- explicit per-asset retention deadlines and downstream-first deletion lineage
  with required storage-erasure proof;
- immutable, content-hashed room snapshots;
- idempotent state transitions scoped to consent and policy versions;
- validated, provenance-bearing Scout observations;
- replayable Scout-event expiry, deferral, queue, and offer transitions;
- substantive offers and independent bids/passes, with one strongest-bidder
  grant for new topics and bounded multi-grants for reactive turns;
- replayable room-feature projections and configurable, content-free gates
  before offers and allocations;
- persisted per-recipient cooldowns after reactive pass or withdrawal;
- independently sampled durable pre-authoring delays and recoverable task leases;
- fresh-read revalidation with pass and withdrawal as successful outcomes;
- immutable authorship cutoffs and prompt hashes before inference;
- a provenance-gated generation outbox plus effectively-once message and
  reaction commits;
- deterministic new-topic and reactive-thread sandboxes, including crossed
  generations, commit-order sequencing, and causal reaction playback; and
- stable thread and reply targets on committed messages, with projections that
  rebuild from the durable room log.
- room and participant evaluation metrics, including crossed-completion counts,
  shown only at the completed playback position to avoid future leakage.

The standalone [technical design](docs/technical-design.md) remains the normative
source for architecture, state and timing semantics, model alternatives, safety
requirements, evaluation, and V1 scope.

See [implementation status](docs/implementation-status.md) for the exact shipped
boundary and the remaining V1 work.
See [synthetic group-chat data](docs/synthetic-data.md) for the fictional-data
boundary, candidate public corpora, and the local Codex generation workflow.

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
Use `--replay-jsonl` to emit one versioned, causally frozen training/evaluation
episode per agent-authored message or reaction.
Use `--transcript-jsonl` to emit a clean, explicitly fictional chat corpus.
To run the ongoing-thread case from the terminal:

```sh
PYTHONPATH=src python3 -m hermano_agents.demo \
  --config src/hermano_agents/data/dummy-reactive-sandbox.json \
  --replay-jsonl
```

Run the same architecture with live fictional persona decisions and speech
served by Codex:

```sh
codex login status
PYTHONPATH=src python3 -m hermano_agents.demo \
  --provider codex \
  --model gpt-5.6-terra \
  --reasoning-effort medium \
  --transcript-jsonl
```

The live adapter uses ephemeral, read-only, JSON-schema-constrained Codex runs
in isolated temporary directories. The Streamlit playback remains deterministic
by default. Its `Live Codex` source requires an explicit generation click and
keeps the result in Streamlit session state, so slider changes and source
reloads do not trigger paid inference.

Load the exactly-three-speaker SAMSum reference subset without committing the
third-party corpus to this repository:

```sh
PYTHONPATH=src python3 -m hermano_agents.samsum --stats
PYTHONPATH=src python3 -m hermano_agents.samsum \
  --output samsum-three-speaker.jsonl
```

The loader reads the published CSV with the system `curl` trust store, retains
only conversations with exactly three distinct speakers, and emits strict
`hermano.reference-conversation.v1` JSONL labeled
`human_constructed_fiction`.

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

Choose `Live room` from the Experience control for an interactive room
containing exactly You, Bot A, and Bot B. The Reply target control distinguishes
room messages, direct replies to one bot, and explicit requests for both bots.
Room messages grant the floor only to the most interested bot; direct replies
invoke only their target; explicit requests for both generate concurrently. A
single responding bot may prompt one high-interest follow-up from the other bot,
which appears as a visible message reply. Reply targeting is one-shot and
returns to Room after each send. Bot A is an exploratory Scout while Bot B is a
skeptical Auditor.

Live-room history exists only in the current Streamlit session and can be
cleared with `Reset room`. It is not written to the room database, a transcript
file, a cache, or any automatic save path.

The UI development extra includes a filesystem watcher, and the checked-in
Streamlit configuration reruns connected sessions when source files change.
