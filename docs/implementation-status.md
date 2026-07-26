# Implementation status

HermanoAgents has a tested deterministic kernel, but it is not yet a deployable
V1. The [technical design](technical-design.md) remains normative.

## Implemented

- Transactional append-only SQLite room log with per-room sequence numbers.
- Immutable room snapshots with stable content hashes and causal cutoffs.
- Provenance-bearing Scout observations and replayable lifecycle transitions.
- New-thread offers with a shared inspiration snapshot.
- Independent Hermano bid, pass, and defer records.
- Offer-kind-aware light allocation: new topics grant only the strongest bidder,
  while reactive turns may issue bounded multiple soft grants.
- Independent configured pre-authoring delays persisted as UTC deadlines.
- Due-task leases, expiry checks, and crash recovery.
- Fresh-read revalidation with withdrawal as a successful terminal result.
- Frozen authorship contexts, prompt hashes, and generation version capture.
- Grounding checks for structured external claims; personal factual claims
  default to blocked.
- Generation outbox records and effectively-once local chat commits.
- Stable thread membership and reply targets on committed messages, plus basic
  thread projections rebuilt from the durable room event log.
- Crossed-generation behavior for reactive turns, where commit order can differ
  from start order.
- A deterministic Option A dummy persona adapter and runnable fictional
  new-topic and reactive-thread sandboxes using explicitly consented dummy
  inputs.
- A local Discord-style Streamlit playback with message provenance, participant
  state, a causal scrubber, plain-English system activity, and a case switcher
  that contrasts single-initiator new topics with concurrent thread replies.
  The reactive fixture includes a follow-up exchange and natural conclusion
  rather than stopping at the first response window.

## Not yet implemented

- Production consent, authorization, retention, deletion, and claim-ledger
  registries.
- JSON Schema wire contracts and database migrations beyond the event-log table.
- Reaction emission and room-feature gates.
- A real persona model or trained adapter, constrained model decoding, or
  provider-backed token streaming.
- Severe in-flight policy cancellation and an external chat gateway.
- Historical import, causal replay datasets, metrics dashboards, and reviewer UI.
- Tenant isolation, production access controls, secrets, and deployment tooling.

The current grounding API verifies claims the caller labels as factual. A real
model path still needs a post-generation claim detector so omitted factual
claims cannot bypass validation.

## Verification

Run:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
ruff format --check .
ruff check .
```

The test suite covers restart recovery, lifecycle legality, idempotent retries,
policy/consent version scoping, pass-versus-timeout behavior, reactive multi-grant
allocation, lease recovery, withdrawal, frozen context cutoffs, provenance
enforcement, outbox deduplication, crossed completion order, and both UI floor
policies.
