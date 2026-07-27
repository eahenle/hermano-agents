# Implementation status

HermanoAgents has a tested deterministic kernel, but it is not yet a deployable
V1. The [technical design](technical-design.md) remains normative.

## Implemented

- Transactional append-only SQLite room log with per-room sequence numbers.
- Ordered transactional SQLite migrations with an applied-version registry,
  persisted event wire versions, and automatic in-place upgrade of the original
  event-log schema.
- Packaged JSON Schema 2020-12 wire contracts for room events and sandbox
  exports, with explicit schema versions and dependency-free boundary
  validation.
- Append-only participant-consent and source-authorization registries with
  version, purpose, data-category, audience, sensitivity, expiry, revocation,
  restart recovery, and idempotency semantics.
- Default-deny policy checks at source ingestion, offer/bid/allocation, task
  claim, revalidation, generation completion, and message/reaction emission.
  Policy revocation during inference discards the draft and records a causal
  `generation.discarded` audit event.
- Durable data-asset lifecycle records with explicit category-specific retention
  deadlines, minimized storage references/hashes, affected subjects, and
  source-to-derived lineage. Deletion requests produce downstream-first plans;
  source completion is blocked until derived assets carry storage-erasure proof.
- Immutable room snapshots with stable content hashes and causal cutoffs.
- Provenance-bearing Scout observations and replayable lifecycle transitions.
- New-thread offers with a shared inspiration snapshot.
- Independent Hermano bid, pass, and defer records.
- Durable per-trigger reactive cooldowns after pass or withdrawal, rebuilt after
  restart and enforced per recipient without blocking idempotent retries.
- Offer-kind-aware light allocation: new topics grant only the strongest bidder,
  while reactive turns may issue bounded multiple soft grants.
- Durable room-feature projections for recent activity, pending offers, active
  tasks, and in-flight generations, with configurable substantive-offer and
  light-allocation capacity gates. Gate inputs and decisions are persisted for
  replay, and new-topic allocation stops if the room changes during bidding.
- Independent configured pre-authoring delays persisted as UTC deadlines.
- Due-task leases, expiry checks, and crash recovery.
- Fresh-read revalidation with withdrawal as a successful terminal result.
- Frozen authorship contexts, prompt hashes, and generation version capture.
- Grounding checks for structured external claims; personal factual claims
  default to blocked unless an active claim-ledger grant matches participant,
  exact claim text, provenance, consent version, purpose, source authorization,
  and expiry.
- Generation outbox records and effectively-once local chat commits.
- Durable reaction emission with an allowlisted gateway, effectively-once
  commits, causal playback, and thread-projection updates.
- Stable thread membership and reply targets on committed messages, plus basic
  thread projections rebuilt from the durable room event log.
- Crossed-generation behavior for reactive turns, where commit order can differ
  from start order.
- Versioned causal replay episodes and JSONL export built from each agent's
  frozen generation or revalidation context, excluding human ingress and all
  events that arrived after the decision cutoff.
- Durable room and participant evaluation metrics for offers, bids, passes,
  grants, timeouts, messages, reactions, withdrawals, and crossed completion
  order, with a causal-safe summary panel in playback.
- A deterministic Option A dummy persona adapter and runnable fictional
  new-topic and reactive-thread sandboxes using explicitly consented dummy
  inputs.
- A Codex-backed Option A fictional persona adapter, defaulting to
  `gpt-5.6-terra` at medium reasoning effort, with ephemeral read-only
  invocations, constrained bid/revalidation/speech schemas, and a clean
  fictional transcript JSONL export. The strongest-bidder rule remains the
  only path to new-topic authorship.
- A session-only interactive three-person room containing the human user, Bot A,
  and Bot B. Room messages grant one floor to the strongest interested bot,
  direct replies invoke only their selected target, and an explicit both-bot
  target permits concurrent answers. A capped high-interest follow-up lets one
  bot reply visibly to the other. The transcript remains only in Streamlit
  session memory and has no automatic persistence path.
- An exactly-three-speaker SAMSum loader with local JSON/JSONL support, safe
  upstream CSV retrieval, a strict `hermano.reference-conversation.v1` export,
  and explicit `human_constructed_fiction` provenance.
- A local Discord-style Streamlit playback with message provenance, participant
  state, a causal scrubber, plain-English system activity, and a case switcher
  that contrasts single-initiator new topics with concurrent thread replies.
  The reactive fixture includes a follow-up exchange and natural conclusion
  rather than stopping at the first response window.

## Not yet implemented

- Storage-specific erasure workers, backup-expiry verification, automatic
  retention scheduling, and participant-facing consent/deletion administration.
- Additional command/input wire contracts.
- Production-tuned intensity, fairness-debt, thread-momentum, and reaction-budget
  gates beyond the deterministic V1 capacity rules.
- A trained persona adapter, token-level constrained decoding, or
  provider-backed token streaming. Current Codex inference constrains final
  structured responses but is request/response rather than token streaming.
- Provider-level active inference cancellation and an external chat gateway.
- General historical import, longitudinal metrics storage/dashboards, and
  reviewer annotation UI. SAMSum is the first narrow reference-corpus ingestion
  path.
- Tenant isolation, production access controls, secrets, and deployment tooling.

The current grounding API verifies claims the caller labels as factual. A real
model path still needs a post-generation claim detector so omitted factual
claims cannot bypass validation.

No corpus retention duration or deletion default has been selected for the
fictional hobby sandbox. The implemented lifecycle registry remains a mechanism,
not a product-policy decision.

## Verification

Run:

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
ruff format --check .
ruff check .
```

The test suite covers restart recovery, lifecycle legality, idempotent retries,
policy/consent version scoping, pass-versus-timeout behavior, reactive multi-grant
allocation, pass/withdraw re-offer cooldowns, lease recovery, withdrawal, frozen
context cutoffs, provenance
enforcement, consent/source revocation before and during authorship, discarded
in-flight output, outbox deduplication, room-gate capacity and sudden-change
enforcement, crossed completion order, and both UI floor policies, including a
causally revealed message reaction.
