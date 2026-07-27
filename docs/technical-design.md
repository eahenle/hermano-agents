# HermanoAgents Technical Design

**Status:** Proposed design; V1 implementation in progress

**Audience:** AI systems, distributed-systems, ML, safety, and product engineers

**Last updated:** 2026-07-26

## 1. Title, status, and summary

HermanoAgents is a wall-clock-driven system for simulating an ongoing multi-party group chat. Each simulated participant is represented by a **Hermano**. Fidelity includes not only written voice, but also whether and when a participant engages, silence, reactions, topic changes, overlapping intention, crossed messages, and group-specific norms.

The architecture separates three authorities:

> **The Scout notices the world. The Conductor decides whether the room can entertain it. The Hermanos decide whether it moves them. The Conductor allocates the opening. Time changes the context. The Hermano still owns the words.**

The Scout normalizes potentially relevant external events. The Conductor is a scheduler and model of the room: it controls access to the conversational floor but not content. Each Hermano owns interest, participation, intent, and final language, including the right to pass after an offer or withdraw after a grant.

V1 targets one consented group, a small number of Hermanos, a structured event queue, one Conductor, replayable state transitions, stochastic delay only before authorship, context revalidation at authorship start, and frozen generation contexts. It starts with one persona model or adapter per Hermano and evaluates whether architectural separation is warranted.

### 1.1 Decision classification

- **Settled:** authority boundaries; the twelve-step new-thread order; substantive offer gate; light allocation gate; soft grants; revalidation after pre-authoring delay; frozen authorship context; no artificial typing delay; new-topic offers grant only the strongest bidder; reactive offers may grant multiple respondents; participant consent and provenance are mandatory.
- **V1 choices:** a durable event log plus transactional scheduler; one persona model/adapter per Hermano; configured rather than learned delay distributions; bounded parallel generation; offline replay first.
- **Open hypotheses:** whether attention and voice localize to different layers; whether two-stage inference improves behavioral fidelity; optimal delay distributions; appropriate reactive multi-grant rate.

## 2. Problem statement

Most chat generation systems treat a conversation as a request that returns an arbitrary-length transcript. That abstraction erases wall-clock time, independent participant attention, decisions not to speak, changing context during hesitation, and concurrent authorship. It tends to produce orderly round-robin dialogue in which every participant is always available and omniscient.

HermanoAgents instead runs continuously. External stimuli arrive asynchronously; active conversation competes with new topics; participants independently assess relevance; scheduled intentions can become stale; and inference consumes real time. The system must preserve enough causal history to explain why a message was offered, bid, granted, authored, emitted, or abandoned without centralizing the participants' semantic decisions in the Conductor.

The key engineering tension is controlled disorder. Strict serialization is easy to reason about but socially implausible. Unbounded concurrency creates spam and incoherence. The design therefore uses durable soft grants, stochastic pre-authoring delays, optimistic revalidation, immutable context snapshots, and explicit concurrency limits.

## 3. Goals

1. Simulate selective participation, silence, reactions, topic initiation, bridging, and withdrawal for a consented group.
2. Preserve the exact settled new-thread control flow and authority boundaries.
3. Model wall-clock timing, asynchronous inputs, concurrent intent, and crossed messages.
4. Make decisions replayable and auditable using immutable input snapshots, model/config versions, and reason codes.
5. Ground real-person simulations in authorized sources and prevent fabricated personal claims.
6. Support offline evaluation against held-out logs and controlled online simulation review.
7. Be implementable as a narrow V1 without assuming unvalidated model decomposition.

### 3.1 Acceptance criteria

V1 is acceptable when:

- every emitted external or personal claim links to an allowed provenance record or is explicitly framed as uncertainty/opinion;
- automated conformance tests prove the twelve-step ordering and all invariants in §10.5;
- a Hermano can pass at offer time and withdraw at revalidation time with no automatic re-offer pressure;
- two grants for one reactive thread offer can schedule and author from distinct snapshots without locks serializing them;
- messages arriving after `generation.context_cutoff_seq` never enter that generation's prompt;
- no configured artificial post-generation or “typing” sleep exists; observed send latency is queueing plus inference/streaming latency;
- event expiry prevents new offers and grants, while already-running generations follow the configured sensitive-event cancellation policy;
- replaying recorded decisions with stubbed deterministic models reproduces state transitions and identifiers;
- per-participant participation/floor-allocation dashboards and privacy audit records are available;
- human reviewers can evaluate blind transcript windows without being told that benchmark targets have already been met. V1 sets baselines and thresholds; it does not invent success numbers in advance.

## 4. Non-goals

- Generating a complete conversation on demand or maximizing message volume.
- Making every Scout event conversation-worthy.
- Letting the Scout select a speaker, wording, or rhetorical angle.
- Letting the Conductor author, paraphrase, or require participant dialogue.
- Claiming a psychologically faithful cognitive model; the Conductor is a computational scheduler.
- Inferring private facts, bypassing source authorization, or simulating non-consenting real people.
- Autonomous web browsing, multi-channel coordination, multimodal generation, or durable autobiographical memory in V1.
- Proving that neural functions occupy particular model layers.
- Reproducing harmful, secret, or identifying traits merely because they exist in historical logs.

## 5. Terminology

| Term | Definition |
|---|---|
| Scout event | Normalized, provenance-bearing observation that may inspire conversation. |
| Room snapshot | Immutable references to ordered messages, threads, participant summaries, pending work, and room metrics at a sequence number. |
| Inspiration context | Room snapshot used when an offer is issued and a Hermano forms a bid. |
| Authorship context | Fresh room snapshot captured after pre-authoring delay, immediately before generation. |
| Offer | Substantive Conductor request for one or more plausible Hermanos to evaluate an event or reactive opportunity. |
| Bid | A Hermano-owned `bid`, `pass`, or `defer` participation decision with coarse intent, not draft prose. |
| Soft grant | Revocable permission to attempt authorship, never an obligation to speak. |
| Revalidation | Hermano decision at the end of delay to start, bridge, reply, react, pass, or withdraw under current context. |
| In-flight generation | Model inference whose input snapshot is frozen; later room messages are invisible to it. |
| Reaction | Lightweight platform affordance attached to a message, distinct from a text message. |
| Thread | Logical topic state that can be active, dormant, merged, or closed; chat ordering remains global. |
| Floor | Scarce opportunity to add activity without overwhelming the room; grants may overlap for reactive turns, never for initiating one new topic. |
| Real-person mode | Consent- and grounding-constrained simulation of actual participants. |
| Fictional story mode | Separate product mode using fictional identities and explicitly fictional events. |

## 6. Design principles

1. **Separate observation, scheduling, and speech.** Component APIs restrict data and actions so authority boundaries are enforceable, not prompt-only conventions.
2. **A grant is permission, not compulsion.** A pass or withdrawal is a successful outcome and establishes a cooldown.
3. **Centralized coordination approximates distributed social judgment.** The Conductor models pace and contention; it is not a puppetmaster or dialogue author.
4. **Time is state.** Store event time, ingestion time, offer time, scheduled time, context cutoffs, inference start/end, and emission time using UTC plus a monotonic clock for durations.
5. **Snapshot, do not pretend omniscience.** Inspiration and authorship contexts may differ. An in-flight generation never changes its prompt.
6. **Allow bounded disorder within an established thread.** A new-topic offer grants only the strongest bidder. Reactive offers may issue multiple soft grants and run inference in parallel; global serialization is limited to committing state and assigning message sequence numbers.
7. **Silence is not a simple negative label.** Availability, exposure, interest, coverage, and reaction choice are separate latent or observed variables.
8. **Ground claims and minimize data.** Provenance, purpose, retention, and consent follow every imported datum.
9. **Prefer inspectable decisions.** Structured reason codes and scores aid debugging, but free-form hidden reasoning is neither stored nor required.
10. **Measure before decomposing.** Do not add a salience model or adapter split until controlled evaluation shows a deficit.

## 7. High-level architecture

```mermaid
flowchart LR
    Sources[Authorized event sources] --> Ingest[Scout connectors]
    Ingest --> Scout[Scout normalize / dedupe / summarize]
    Scout --> EQ[(Event queue)]
    Chat[Chat gateway] --> Log[(Append-only room log)]
    EQ --> Conductor[Conductor scheduler + room model]
    Log --> Snap[Snapshot builder]
    Snap --> Conductor
    Conductor --> Offers[(Offers and grants)]
    Offers --> H1[Hermano A]
    Offers --> H2[Hermano B]
    Offers --> HN[Hermano N]
    H1 --> Sched[Durable authoring scheduler]
    H2 --> Sched
    HN --> Sched
    Sched --> Reval[Revalidation workers]
    Snap --> Reval
    Reval --> Infer[Bounded inference pool]
    Infer --> Chat
    Conductor --> Audit[(Decision / audit log)]
    Scout --> Prov[(Provenance store)]
    Reval --> Audit
    Infer --> Audit
    Policy[Consent, grounding, access policy] --> Ingest
    Policy --> Reval
    Policy --> Infer
    Log --> Metrics[Evaluation + observability]
    Audit --> Metrics
```

### 7.1 Runtime boundaries

- **Control plane:** consent registry, source authorization, model/config registry, retention jobs, policy configuration.
- **Data plane:** Scout ingestion, event queue, room event log, Conductor ticks, Hermano bid/revalidation calls, scheduling, inference, emission.
- **Evaluation plane:** de-identified replay datasets, shadow decisions, metrics, reviewer tooling. It cannot emit to the live room.

An append-only room log is the causal source of truth. Derived participant/thread state is versioned and rebuildable. Workers use idempotency keys and compare-and-swap transitions. Delivery is at-least-once; state transitions and chat emission are effectively-once through an outbox keyed by `generation_id`.

## 8. End-to-end new-thread flow

The following order is normative and must not be collapsed:

1. **Observe:** Scout detects, normalizes, deduplicates, summarizes, timestamps, classifies sensitivity, attaches provenance, and queues an event.
2. **Substantive room gate:** Conductor evaluates room absorbability, event freshness, churn, active intensity, pending replies, and in-flight work. It defers/expires the event or selects plausible recipients.
3. **Offer:** Conductor creates one offer sharing the same inspiration snapshot with selected Hermanos. It provides event facts and room state, not a rhetorical angle.
4. **Independent bid:** each recipient returns `bid`, `pass`, or `defer`. A bid includes strength, coarse action class, relevance reasons, and optional redundancy key; it contains no final prose.
5. **Light allocation gate:** Conductor checks freshness, sudden room change, fairness, concurrency budget, and redundant openings. It does not optimize the message's content.
6. **Soft grant:** zero or one bidder receives an expiring grant. If any valid bids exist, it must be the strongest bid under the configured deterministic tie-break.
7. **Pre-authoring delay:** the grant samples a delay and persists a scheduled task. No model prompt is frozen yet.
8. **Fresh read:** when due, the Hermano receives current room state and re-evaluates.
9. **Revalidate:** it chooses `start_thread`, `bridge`, `reply`, `react`, `pass`, or `withdraw`.
10. **Begin inference:** for text actions, a policy-filtered authorship snapshot is captured and inference begins.
11. **Freeze context:** `context_cutoff_seq` and prompt hash are immutable for that generation.
12. **Stream naturally:** tokens stream through the chat gateway; inference supplies typing latency. There is no stochastic typing sleep.

```mermaid
sequenceDiagram
    participant S as Scout
    participant C as Conductor
    participant A as Hermano A
    participant B as Hermano B
    participant Q as Scheduler
    participant G as Chat/Generation
    S->>C: queued event + provenance
    C->>C: substantive room-readiness gate
    C-->>A: offer(event, inspiration snapshot #410)
    C-->>B: offer(event, inspiration snapshot #410)
    par independent decisions
      A->>C: bid(start, 0.72)
    and
      B->>C: bid(start, 0.66)
    end
    C->>C: light allocation gate
    C-->>A: soft grant
    C->>Q: schedule A + sampled delay
    Q-->>A: due; current snapshot #412
    A->>A: revalidate → start
    A->>G: begin inference; freeze #412
    G-->>G: stream and emit message #413
```

### 8.1 Implementation-oriented pseudocode

```text
on_scout_event(raw):
  assert source_authorized(raw.source)
  event = normalize_and_classify(raw)
  if dedupe_match(event): merge_provenance_and_exit()
  append(EVENT_QUEUED, event)

on_conductor_tick(room_id):
  room = snapshot(room_id)
  for event in eligible_events(room.now):
    if expired(event): transition(event, EXPIRED); continue
    gate = assess_room_absorbability(room, event)       # substantive
    if not gate.offer_now: defer(event, gate.retry_at, gate.reason); continue
    offer = create_offer(event, gate.recipients, room.ref)
    dispatch_independently(offer)

on_bid_deadline(offer_id):
  current = snapshot(offer.room_id)
  bids = collect_responses(offer_id)                    # absence != pass
  grants = light_allocate(bids, current,
      constraints=[freshness, fairness, concurrency, redundancy])
  for grant in grants:
    delay = sample_configured_delay(grant.hermano_id, grant.action_class)
    scheduled_for_utc = utc_now() + delay
    persist_grant_and_task(grant,
        sampled_delay=delay, scheduled_for_utc=scheduled_for_utc)

on_scheduler_load(task):
  # A monotonic deadline is process-local and must never be persisted.
  remaining = max(ZERO, task.scheduled_for_utc - utc_now())
  arm_process_timer(task.id, monotonic_now() + remaining)

on_authoring_task_due(task_id):
  claim_task_idempotently(task_id)
  if grant_expired_or_policy_revoked(task_id): withdraw(POLICY_OR_EXPIRY); return
  current = snapshot(task.room_id)
  decision = hermano.revalidate(task.inspiration_ref, current, task.event)
  persist(decision)
  if decision.action in [PASS, WITHDRAW, DEFER]: close_without_message(); return
  if decision.action == REACT: emit_reaction_idempotently(decision); return
  context = freeze_authorship_context(current, policy_filter(task))
  generation = create_generation(context_cutoff_seq=context.seq,
                                 prompt_hash=hash(context), decision=decision)
  stream_model_to_outbox(generation)                    # no typing delay
  commit_chat_message_idempotently(generation.id)
```

### 8.2 Normal trace

| Wall time | Transition |
|---|---|
| 10:00:00 | Scout queues a sourced technical release `evt-17`; expiry is 18:00. |
| 10:01:00 | Room is quiet; Conductor offers it to A and C at inspiration sequence 205. |
| 10:01:03 | A bids `start_thread`; C passes as low interest. |
| 10:01:05 | Light gate grants A; a 42-second pre-authoring delay is sampled. |
| 10:01:47 | At sequence 207, A revalidates and chooses `bridge` because a related thread appeared. |
| 10:01:48 | Inference begins with authorship cutoff 207. |
| 10:01:51 | Streaming starts; final message commits at sequence 208. No extra typing delay is added. |

### 8.3 Concurrent trace with crossed messages

At sequence 500, an established thread receives a direct question. A and B both bid on the reactive offer and receive grants. A's delay ends at 14:00:10 and freezes snapshot 501. B's delay ends at 14:00:12 and freezes snapshot 501 because A is still generating. B finishes first and commits message 502 at 14:00:14. A commits message 503 at 14:00:16. A's message does not acknowledge B because B's message was posted after A began inference. This is a valid crossed-message outcome within an ongoing thread; it is not permitted for broaching a totally new topic.

### 8.4 Winning Hermano withdraws

At sequence 700, C is the sole bidder and receives a soft grant. During its delay, a human participant posts the same news and a complete explanation at sequence 702. At task time, C sees 702 and returns `withdraw` with reason `already_covered`. The task closes, the event records coverage, and the Conductor does not pressure C with the same event. No fallback speaker is automatically forced; a future offer requires a materially changed event or explicit deferral policy.

## 9. Reactive turn-taking flow

Reactive turns begin from room activity rather than a Scout event:

1. A committed message or reaction updates room and thread projections.
2. Conductor assesses whether a response window exists, considering direct address, unanswered questions, pace, intensity, participation, and in-flight work.
3. It offers the floor to zero or more plausible Hermanos. The offer identifies the triggering message/thread and permitted action classes, not a desired answer.
4. Each Hermano independently chooses `respond`, `react`, `pass`, or `defer` and may state a coarse intent.
5. The light gate may issue zero, one, or several reactive grants, subject to concurrency and redundancy limits. Each grant retains the same delay, revalidation, snapshot, and inference rules.
6. A delayed recipient may withdraw if the question was answered or react instead of sending text.

V1 has no unsolicited interrupt bid. Consequently, Hermanos only act after a Scout-event or reactive offer. A later version may permit rate-limited interrupts subject to a Conductor floor gate; the Hermano would still own the proposed intent.

Reactive offers have short expiry and a `do_not_reoffer_before` time after pass/withdraw. Non-response to an offer is recorded as `unknown/no_observation`, not converted into a pass.

## 10. Timing and concurrency semantics

### 10.1 Two contexts

**Inspiration context** is immutable room state at offer creation, referenced by `offer.inspiration_context_ref`. It explains why the event seemed relevant and is the context for bid/pass. **Authorship context** is newly captured when the scheduled delay ends, after revalidation, and immediately before inference. It determines actual wording. The prompt may include the sourced event and a compact record of the earlier coarse intent, but current messages come only from the authorship snapshot.

The contexts are expected to differ. Store both sequence numbers, timestamps, policy-filter versions, and hashes. Never overwrite one with the other.

### 10.2 Clock model

- Persist the sampled duration and an absolute `scheduled_for` UTC timestamp. Never persist
  a monotonic-clock reading or deadline: its epoch is local to a process and cannot be
  interpreted reliably after a restart or on another worker.
- Sequence room events with an increasing per-room sequence number; wall-clock timestamps do not establish causality.
- Define the intended delay as persisted `sampled_delay_ms`; separately measure
  scheduler lateness as `authorship_attempted_at_utc - scheduled_for`. A monotonic
  duration may measure one worker's active wait, but must not span processes or restarts.
- While a worker is running, derive a process-local monotonic timer from the remaining
  interval between `scheduled_for` and the worker's current UTC time. This protects the
  active wait from wall-clock adjustments without making the monotonic value durable.
- On startup, recovery, or task migration, reconstruct remaining work from
  `scheduled_for`. Treat a past deadline as immediately eligible, subject to lease,
  expiry, and policy checks; clamp implausibly future deadlines under policy and emit an
  audit event.
- Expiry is evaluated both before offer and before grant/revalidation to handle queue delays.

### 10.3 Concurrent inference

Inference workers run concurrently up to room and participant limits. Each generation owns an immutable cutoff. Commits receive sequence numbers in commit order, not inference-start order. Neither completion order nor token streaming changes prompts already in flight. A transactional outbox prevents duplicate sends after retry.

V1 may use a bounded inference pool even if infrastructure executes some generations serially; semantic state must not assume serialization. Replay tests use controlled barriers to exercise crossed completions.

### 10.4 Cancellation

A grant can be revoked before inference for consent withdrawal, source invalidation, expiry, or safety policy. Normal conversational change is handled by Hermano revalidation, not unilateral Conductor cancellation. Once inference starts, ordinary new messages do not cancel it. Consent or severe safety revocation may stop and discard an in-flight generation before emission, with an audit record.

### 10.5 Explicit invariants

1. `offered_at < bid_at <= allocation_at <= grant_at <= scheduled_for <= inference_started_at < emitted_at` for the applicable path; passes and withdrawals terminate earlier.
2. A bid references exactly one offer and its inspiration context; a grant references an actual bid.
3. The allocation gate cannot create dialogue text, detailed arguments, jokes, or rhetorical directives.
4. Every grant permits withdrawal; `grant` never implies `message`.
5. No inference begins before post-delay revalidation succeeds.
6. `authorship_context.seq >= inspiration_context.seq` within a room.
7. Generation input contains no room item with `seq > context_cutoff_seq`.
8. No separate stochastic typing delay is scheduled after inference starts.
9. A new-topic offer has at most one grant, awarded to the strongest bidder. Multiple grants are legal only for reactive offers on an established thread; they do not share delay samples or mutable prompts.
10. Scout events never name a preferred speaker or contain generated final dialogue.
11. A pass is not retried until offer cooldown expires or material state/event revision is recorded.
12. Real-person first-person factual claims require claim-level provenance or must be blocked/reframed.
13. State transitions are append-only, idempotent, and scoped to one consent/policy version.

## 11. Component responsibilities

### 11.1 Scout

**Does:** polls or receives authorized sources; validates access grants; canonicalizes URLs/entities/time; assigns content hashes; deduplicates; produces factual summaries; records observed/published/ingested time; sets expiry, sensitivity, and confidence; retains provenance according to policy.

**Does not:** decide conversation worthiness, recipients, participation, angle, or chat prose. Its relevance features are descriptive (category, locality, novelty), not speaker selection.

### 11.2 Conductor

Maintains derived room features: message rate, silence, tone/intensity labels with confidence, active/dormant threads, momentum, unanswered/direct replies, participation windows, pending offers, grants and generations, topic churn, and capacity. Its substantive gate determines *whether now* and *who may evaluate*. Its allocation gate is deliberately perfunctory: validate bids, manage contention/fairness/redundancy, and issue zero or more soft grants.

The Conductor API cannot send chat messages and must not receive a prose-generation tool. Its outputs use enumerated scheduling actions and bounded reason codes. Tests reject content-like allocation fields.

### 11.3 Hermanos

Each Hermano owns subjective relevance, attention conditional on known availability, bid/pass/defer, coarse intent, revalidation, action class, voice, and final message. Persona inputs include only consented history and policy-filtered memories. The interface explicitly supports pass and withdrawal at every pre-inference stage.

### 11.4 Scheduler and chat gateway

The scheduler durably manages delayed tasks, leases, retries, cooldowns, and concurrency budgets. It does not synthesize decisions. The gateway streams model output, validates grounding/safety, and uses an outbox to commit messages/reactions exactly once from the user's perspective.

## 12. State and data schemas

Schemas below are concrete JSON examples, not final wire specifications. IDs are opaque; timestamps are UTC; `schema_version`, `room_id`, consent/policy version, and audit metadata are required in production.

### 12.1 Scout event

```json
{
  "schema_version": 1,
  "event_id": "evt_01J9",
  "room_id": "room_alpha",
  "state": "queued",
  "kind": "technical_release",
  "title": "Project X version 2.1 released",
  "summary": "Release notes describe a new scheduler API and two fixes.",
  "facts": [{"claim": "Version 2.1 was published", "provenance_id": "prov_44"}],
  "observed_at": "2026-07-25T10:00:00Z",
  "source_published_at": "2026-07-25T09:40:00Z",
  "ingested_at": "2026-07-25T10:00:02Z",
  "expires_at": "2026-07-26T10:00:00Z",
  "dedupe_key": "release:project-x:2.1",
  "sensitivity": "public",
  "source_refs": [{"provenance_id": "prov_44", "authorization_id": "auth_public_web"}],
  "revision": 1
}
```

### 12.2 Conductor offer

```json
{
  "offer_id": "off_201",
  "kind": "new_thread",
  "event_id": "evt_01J9",
  "inspiration_context_ref": {"room_id": "room_alpha", "seq": 205, "hash": "sha256:abc"},
  "recipient_ids": ["hermano_a", "hermano_c"],
  "allowed_actions": ["bid", "pass", "defer"],
  "room_gate": {"decision": "offer_now", "reason_codes": ["LOW_PACE", "EVENT_FRESH"]},
  "created_at": "2026-07-25T10:01:00Z",
  "bid_deadline": "2026-07-25T10:01:05Z",
  "do_not_reoffer_before": "2026-07-25T11:01:00Z"
}
```

### 12.3 Hermano bid

```json
{
  "bid_id": "bid_88",
  "offer_id": "off_201",
  "hermano_id": "hermano_a",
  "decision": "bid",
  "action_class": "start_or_bridge",
  "strength": 0.72,
  "reason_codes": ["SUBJECT_INTEREST", "GROUP_RELEVANCE"],
  "coarse_intent": "connect the release to the group's scheduler discussion",
  "redundancy_key": "project-x-scheduler-api",
  "inspiration_context_ref": {"seq": 205, "hash": "sha256:abc"},
  "created_at": "2026-07-25T10:01:03Z"
}
```

A pass uses `"decision":"pass"`, an optional reason such as `LOW_INTEREST`, and no intent. A missing response becomes `offer_timeout`, not a bid or intentional pass.

### 12.4 Soft grant and scheduled authoring task

```json
{
  "grant_id": "grant_31",
  "bid_id": "bid_88",
  "event_id": "evt_01J9",
  "hermano_id": "hermano_a",
  "state": "scheduled",
  "allocation_reason_codes": ["VALID_BID", "CAPACITY_AVAILABLE"],
  "granted_at": "2026-07-25T10:01:05Z",
  "grant_expires_at": "2026-07-25T10:03:00Z",
  "revocable": true,
  "task": {
    "task_id": "task_77",
    "sampled_delay_ms": 42000,
    "delay_policy_version": "configured-v1",
    "scheduled_for": "2026-07-25T10:01:47Z",
    "timer_semantics": "persist_utc_derive_process_monotonic",
    "attempt": 0,
    "lease_owner": null,
    "idempotency_key": "author:grant_31"
  }
}
```

### 12.5 Authorship revalidation and in-flight generation

```json
{
  "revalidation_id": "rev_77",
  "task_id": "task_77",
  "decision": "bridge",
  "reason_codes": ["RELATED_THREAD_NOW_ACTIVE"],
  "authorship_context_ref": {"room_id": "room_alpha", "seq": 207, "hash": "sha256:def"},
  "target_thread_id": "thread_scheduler",
  "created_at": "2026-07-25T10:01:47Z",
  "generation": {
    "generation_id": "gen_55",
    "state": "streaming",
    "model_version": "base-plus-hermano-a-v1",
    "prompt_template_version": "speak-v1",
    "context_cutoff_seq": 207,
    "prompt_hash": "sha256:789",
    "started_at": "2026-07-25T10:01:48Z",
    "first_token_at": "2026-07-25T10:01:49Z",
    "completed_at": null,
    "outbox_key": "chat:gen_55"
  }
}
```

For withdrawal, `decision` is `withdraw`, `reason_codes` may contain `ALREADY_COVERED`, and `generation` is absent.

### 12.6 Conversation thread

```json
{
  "thread_id": "thread_scheduler",
  "room_id": "room_alpha",
  "state": "active",
  "label": "scheduler design",
  "opened_by_message_id": "msg_180",
  "message_ids": ["msg_180", "msg_184"],
  "related_event_ids": ["evt_01J9"],
  "momentum": 0.64,
  "last_activity_at": "2026-07-25T10:01:51Z",
  "merged_into": null,
  "version": 4
}
```

### 12.7 Participant state

```json
{
  "hermano_id": "hermano_a",
  "room_id": "room_alpha",
  "availability": {"state": "unknown", "source": "no_presence_signal"},
  "recent_activity": {"messages_1h": 2, "reactions_1h": 1, "last_seq": 190},
  "pending": {"offers": 0, "grants": 1, "generations": 0},
  "cooldowns": {"evt_01J9": "2026-07-25T11:01:00Z"},
  "attention_summary_ref": "derived:attention:91",
  "consent_version": "consent_2026_04",
  "persona_model_version": "persona_a_v1",
  "projection_seq": 205
}
```

`availability=unknown` must not be treated as present or uninterested. Presence signals require separate consent.

### 12.8 Event deferral/expiry

```json
{
  "event_id": "evt_01J9",
  "transition": "deferred",
  "from_state": "queued",
  "reason_codes": ["ROOM_HIGH_INTENSITY"],
  "retry_not_before": "2026-07-25T10:30:00Z",
  "hard_expires_at": "2026-07-26T10:00:00Z",
  "attempt_count": 1,
  "recorded_at": "2026-07-25T10:01:00Z"
}
```

Expiry is terminal for new offers. Deferral is bounded by attempt count, minimum backoff, event freshness, and hard expiry.

### 12.9 Lifecycle

The Scout event aggregate follows:

```text
observed → normalized → queued ↔ deferred → offered
                                      ├→ expired
offered → declined | bid | deferred | expired
bid → not_granted | granted
granted → scheduled → revalidated
revalidated → authoring → emitted
            ├→ reacted
            ├→ passed
            ├→ withdrawn
            └→ deferred (only while event remains fresh)
```

Multiple offers, bids, and grants are child aggregates; therefore an event can have both `emitted` and `withdrawn` outcomes across participants. The event's terminal summary is `covered`, `exhausted`, or `expired`, not a single participant task state.

## 13. Model and adapter alternatives

### 13.1 Decision matrix

| Criterion | A. One persona model/LoRA | B. Early/deep attention + late voice adapters | C. Two-stage thinking/participation + speaking |
|---|---|---|---|
| V1 data need | Lowest; unified examples | High; needs factorized or multi-task supervision | Medium-high; needs action/intent plus paired renderings |
| Voice contamination | Possible in structured decisions | Intended separation, but composition can interfere | Explicit boundary, yet intent text can leak style |
| Interpretability | Moderate via structured outputs | Low-moderate; layer effects are hard to attribute | Highest at stage boundary |
| Latency/cost | Lowest; one pass per decision | Near one-pass if adapters compose; serving complexity rises | Highest if sequential model calls |
| Adapter composition | Simple | Technically and empirically risky; ordering/scaling matter | Optional; components can differ independently |
| Debuggability | Simple end-to-end, harder attribution | Hardest due to interaction across layers | Easier to isolate action versus rendering failures |
| Fidelity upside | Unified persona may learn correlations naturally | Hypothetical localized control | Can specialize decisions and voice |
| Principal risk | Right voice/wrong action or vice versa | Unsupported layer-localization assumption; scarce labels | Semantic bottleneck, generic speech, doubled errors/cost |

### 13.2 Option A: one persona model or LoRA per Hermano

One adapted model produces typed outputs for bid and revalidation and produces prose for speaking. It can share the person's correlations between what they notice and how they write. It requires the least serving machinery and supports end-to-end fine-tuning. Risks are task interference, voice markers leaking into JSON, limited attribution when action is right but voice is wrong, and persona adapters learning group leakage rather than participant behavior. Separate prompts/output heads or constrained decoding can reduce format contamination without asserting a separate salience model.

### 13.3 Option B: two adapters per Hermano

An earlier/deeper adapter is hypothesized to affect attention/participation; a later/output-side adapter is hypothesized to affect voice. Potential benefits are reusable voice and attention modules and single-forward-pass latency. Risks are substantial: transformer representations are distributed; adapter placement does not guarantee functional localization; composition order, scaling, rank, quantization, and base-model updates interact; factorized training labels are scarce; and failures are difficult to attribute. Layer localization is an experiment, not an architectural fact.

### 13.4 Option C: two-stage Hermano

A participation stage returns a constrained action, target, relevance, and concise semantic intent. A speaking stage sees that result plus the frozen authorship context and renders text. This yields a clean inspection boundary, permits independently evaluated models, and can stop before a costly speaking call. It also adds latency/cost, creates two versioned failure surfaces, and can flatten a person's voice if the semantic plan is too prescriptive. Conversely, if the intent is free-form prose, it may leak syntax, jokes, or phrasing into the speaker and make the claimed separation illusory. The interface should therefore use enumerated actions, entity/message references, and a short content-neutral proposition—not a draft or chain of thought.

### 13.5 V1 recommendation and escalation experiment

Use **Option A**: one base model plus one persona adapter (or prompt-based persona where training data is insufficient) per Hermano, with distinct constrained prompts for bid, revalidation, and speech. This is the minimal falsifiable baseline. Do not introduce a separate salience model by default.

On identical consented train/validation splits, compare A with C first; test B only if adapter research capacity and factorized labels exist. Replay frozen room windows and evaluate: action calibration (bid/pass, action class, target), voice judgments, next-speaker ranking, latency/cost, content grounding, and error attribution. Use participant-stratified blind human review and paired bootstrap confidence intervals. Move to C only if it yields a practically meaningful, predeclared improvement in action and/or voice fidelity without unacceptable latency, and ablations show the stage boundary—not extra parameters or calls—causes the gain. Move to B only if layer-placement and adapter-composition ablations consistently outperform parameter-matched A. Thresholds must be agreed before results; this document claims none.

## 14. Training-data strategy

### 14.1 Required signals

| Capability | Useful examples/features |
|---|---|
| Written voice | Consented authored messages with surrounding context, audience, edits/deletions policy, and time period. |
| Speaker selection | Candidate sets at each message, actual next speaker(s), availability uncertainty, reply targets. |
| Bid/pass | Event/context windows plus explicit participant annotations or weak outcomes. |
| Reactions | Reaction type, target message, alternative text response window, platform affordances. |
| Silence | Exposure/availability bounds, elapsed time, later behavior; never absence alone. |
| Topic initiation | Thread boundaries, external-event links, idle duration, initiator, novelty. |
| Thread bridging | Messages linked to both active and new topics; reply/thread annotations. |
| Withdrawals | Synthetic replay interventions and prospective logs of granted-but-abandoned tasks. |
| Response latency | Message arrival/read proxies, local time, availability, thread type; censored observations. |
| Personal relevance | Participant-authorized interests/relationships and sourced event links, with expiry. |
| Group norms | Turn overlap, reaction norms, message length, humor/seriousness context, topic churn, participation distribution. |

### 14.2 The missing-negative problem

Logs show what people sent, not every message they considered. An absent response may mean no exposure, unavailability, late arrival, low interest, inhibition because another person covered it, or preference for a reaction. Treating every non-speaker as an intentional pass would train systematic under-participation and false certainty.

Construct weak labels with confidence and censoring:

- **High-confidence positives:** authored messages/reactions with clear targets and timestamps.
- **Explicit negatives:** opt-in annotation sessions where participants label sampled historical windows `would respond`, `would react`, `not interested`, `unavailable/unknown`, `already covered`, or `saw too late`.
- **Exposure-bounded weak negatives:** only when authorized read receipts/presence establish exposure; label probabilistically, never as definitive disinterest.
- **Coverage counterfactuals:** replay a window with another participant's reply inserted earlier and ask whether the original speaker would withdraw, bridge, or repeat.
- **Time-shifted replay:** reveal messages in causal order and solicit decisions at offer and post-delay points. This directly trains context change and withdrawal.
- **Matched candidate sets:** for an actual next message, sample participants with similar availability/history; use ranking loss and mark unknown candidates as censored.
- **Reaction alternatives:** distinguish an observed reaction from no activity and from text response; do not collapse them.
- **Synthetic perturbations:** remove, reorder, or delay messages to test decision consistency. Use these for robustness, not as claims about real intent.
- **Prospective simulation review:** collect pass/withdraw reason codes and participant/reviewer corrections; never silently relabel historical absence.

Dataset rows carry `label_source`, `confidence`, `exposure_state`, `availability_state`, `censoring`, `consent_version`, and provenance. Split chronologically and by thread/event to avoid near-duplicate leakage. Keep identity-specific training/evaluation access isolated.

### 14.3 Training objectives

Use multi-task losses for bid/pass calibration, action class, reply target, reaction selection, next-speaker ranking, and language modeling. Weight weak labels by confidence; model latency as a censored distribution rather than regression on observed response gaps. Calibrate per participant only where sample size permits; otherwise use hierarchical group priors. Voice training excludes quoted text, bot messages, and other participants' forwarded content to reduce contamination.

## 15. Privacy, consent, and grounding

1. **Explicit consent:** every real participant opts in to purposes, data categories, sources, audiences, retention, training versus inference, and revocation. Group deployment requires all represented participants' consent and clear disclosure to viewers.
2. **Provenance:** imported messages retain author, platform/export identifier, timestamp, edit state, importer, authorization, content hash, and transformations. Generated summaries link to source spans without copying beyond retention policy.
3. **Authorized personal sources:** connectors use least-privilege scopes, allowlists, revocable credentials in a secrets manager, and per-source purpose checks. “Publicly accessible” is not automatically authorized personal training data.
4. **Grounding:** real-person mode uses a claim ledger. First-person personal facts—medical appointments, family developments, work events, travel, purchases, or experiences—must be supported by an authorized source valid for that use. Unsupported claims are blocked, changed to non-factual questions/opinions where faithful, or withdrawn. Prompts alone are insufficient; apply pre- and post-generation checks.
5. **Mode separation:** real-person and fictional story modes use separate namespaces, credentials, models/adapters, databases, UI labels, and deployment policies. Fictional events cannot enter real-person retrieval.
6. **Identity boundaries:** generated accounts are visibly synthetic, cannot authenticate as participants, and must not send to third parties as the person. Export includes simulation metadata. Voice fidelity does not authorize impersonation.
7. **Deletion:** maintain data lineage from source to derived examples, embeddings, adapters, caches, logs, and backups. Revocation stops new processing immediately; deletion jobs are auditable and bounded by a documented backup expiry. Retrain or unlearn affected adapters according to policy.
8. **Access control:** tenant/room isolation, role- and purpose-based access, short-lived service credentials, encryption in transit/at rest, and separate privileges for raw content, derived features, and review.
9. **Audit:** append-only records cover reads of sensitive sources, offer/grant decisions, model/config/policy versions, context hashes, claim provenance, emissions, overrides, and deletion. Do not log chain-of-thought or unnecessary raw prompts.
10. **Retention:** public event content, personal sources, imported chat, prompt snapshots, and metrics have distinct minimization/retention schedules. Store hashes/references where full source retention is unnecessary.
11. **Sensitive events:** medical, family, financial, location, legal, workplace-confidential, and crisis events default to `do_not_offer`; explicit source- and purpose-specific opt-in is required. Safety policy can narrow authorized use further.

Threat modeling must cover prompt injection in Scout sources, poisoned chat imports, cross-room retrieval, insider access, model inversion, accidental real/fictional mixing, and messages emitted after consent revocation.

## 16. Observability and evaluation

### 16.1 Metrics

| Dimension | Measures |
|---|---|
| Voice fidelity | Blind participant/peer ratings; stylometric distance as a diagnostic, not sole goal; content-controlled A/B preference. |
| Bid/pass | Precision/recall and calibration against annotated decisions; appropriate bid/pass rate by participant/event class; offer timeout separate. |
| Participation | Messages/reactions/offers per participant versus held-out distributions; over/under-participation residuals conditioned on availability. |
| Speaker selection | Top-k/mean reciprocal rank for next speaker; multi-label scoring for near-simultaneous speakers. |
| Topic timing | Difference from observed opening opportunity; hazard calibration; openings during high-intensity windows. |
| Churn/continuity | Thread starts per hour, topic survival, return-to-thread rate, semantic continuity, premature suppression. |
| Redundancy | Same-event openings within a window, semantic duplication score, complementary versus redundant reviewer labels. |
| Freshness | Offer/emission age relative to published/observed time; expired offer count; deferral count. |
| Concurrency realism | Overlap and crossed-message rates, start/commit inversion, withdrawal-after-coverage, reviewer plausibility. |
| Action choice | Reaction-versus-message confusion matrix; pass/defer/withdraw reason accuracy. |
| Fairness | Offer, grant, and emission shares; grant conditional on comparable bid strength; maximum starvation window; exposure-conditioned residuals. |
| Conductor overreach | Schema violations/content directives; bids apparently copied from gate text; grants without bids; forced post-pass reoffers. |
| Latency | Offer-to-bid, grant-to-attempt, queue wait, inference time-to-first-token/completion, commit latency; distributions by participant/action/time. |
| Holistic realism | Blind human judgments of participant authenticity, group authenticity, timing, coherence, and “too orderly/too chaotic.” |

Fairness is not equal message count. Report opportunity, interest, availability uncertainty, bid, grant, and emission separately. Do not force quiet participants to match active ones.

### 16.2 Offline held-out replay

Build chronological replay episodes from consented logs. At each causal cutoff, hide future messages, inject only historically available sourced events, and ask the system for offers, bids, delays, revalidation, and output. Score decisions at multiple plausible futures rather than demanding one exact transcript. Counterfactual replay perturbs delays and intervening messages to test withdrawal, bridging, and frozen-context behavior. Never expose held-out future text to prompts or derived summaries.

Use participant-, time-, and thread-stratified slices; compare against simple baselines such as recent-speaker, round-robin, group-frequency, and always-pass/always-bid. Report uncertainty and qualitative error taxonomy, not a single aggregate “human likeness” score.

### 16.3 Online simulation review

Run in a sandbox that cannot message real channels. Reviewers inspect time-scaled and real-time sessions, decision timelines, provenance, and paired architecture variants. Include deliberately quiet periods and event floods. Participants can flag voice errors, wrong hooks, overexposure, sensitive facts, and implausible timing. Safety violations stop the review and enter incident handling; they are not merely metric errors.

### 16.4 Operational telemetry

Trace `event_id → offer_id → bid_id → grant_id → task_id → revalidation_id → generation_id → message_id`. Dashboards expose queue age, transition counts, expiries, retry/duplicate suppression, inference saturation, context-cutoff violations, and policy blocks. Alerts cover stale-event loops, source authorization failures, fairness drift, abnormal bid collapse, and unsupported personal-claim attempts. Telemetry is access-controlled and content-minimized.

## 17. Failure modes and mitigations

| Failure | Detection | Mitigation |
|---|---|---|
| Every Hermano bids | Bid rate/calibration spike across low-relevance events | Better explicit negatives; per-Hermano calibration; stronger pass examples; do not solve by Conductor content selection. |
| No Hermano bids | Bid collapse, high decline rate | Audit prompt/model drift and overstrong penalties; improve positives; allow silence while checking offer plausibility. |
| Conductor favors one participant | Conditional offer/grant disparity, starvation windows | Separate offer and grant audits; bounded fairness debt; shadow counterfactual allocations. |
| Scout floods trivia | Queue age, dedupe ratio, low offer/bid yield | Source quotas, novelty/dedupe, event quality threshold, backpressure and expiry; Scout still does not choose speakers. |
| Healthy topic changes suppressed | Long silence despite fresh high-interest events; replay misses openings | Calibrate substantive gate; cap deferrals; review intensity/churn features. |
| Topics change too frequently | Starts/hour and short thread survival spike | Absorbability thresholds, cooldowns, active-thread momentum, event batching. |
| Conductor decides content | Content-like schema fields or correlated phrasing | Strict enumerated API, no generation tool, schema lint, prompt and output audits. |
| Correct voice, wrong hook | Low target/action accuracy despite high voice rating | Add causal-context/target training and revalidation examples; inspect retrieval. |
| Right action, generic voice | Action metrics pass, blind voice ratings fail | Improve participant-authored data and persona adapter; content-controlled voice evaluation. |
| Unnaturally sequential responses inside ongoing threads | Zero overlaps/crossings; deterministic completion order | Reactive multi-grants, independent delays, bounded parallel workers, barrier tests. Never add overlap by granting multiple new-topic initiators. |
| Agents know future messages | Prompt includes sequence beyond cutoff; retrospective references | Immutable snapshots, prompt hashes, causal replay tests, no mutable retrieval during generation. |
| Personal event hallucination | Unsupported first-person claim | Claim ledger, post-generation grounding gate, default-deny sensitive categories, incident review. |
| Stale event repeatedly offered | Offer age/attempt alerts | Hard expiry, bounded deferral, dedupe, terminal coverage/exhaustion state. |
| Agents repeat the same point | Semantic duplication and reviewer flags | Redundancy keys at light gate; post-delay coverage revalidation; tolerate plausible residual overlap. |
| Pass causes repeated pressure | Same-event reoffers inside cooldown | Durable pass cooldown and material-change requirement; audit violation alert. |

Additional risks include reaction spam (reaction budgets), thread classifier drift (human-correctable links and versioned projections), duplicate sends after retry (transactional outbox), inference starvation (room/participant concurrency limits), and silent source revocation (authorization check at ingestion and revalidation).

## 18. V1 implementation plan

### 18.1 Scope

- One isolated group chat with approximately 3–6 consented Hermanos.
- Structured, manually/API-fed Scout event queue; no autonomous browsing.
- One Conductor with deterministic features and configurable/rule-based gates before learned scheduling.
- Offer, bid, pass, defer, light allocation, soft grant, withdrawal, reaction, and text actions.
- Configured stochastic delay only before authorship; revalidation when due.
- Immutable authorship snapshots and natural inference-streaming latency.
- One strongest-bidder grant for new topics; bounded multi-grants for reactive turns; a small bounded inference pool.
- Basic thread projection, provenance/claim ledger, audit log, consent checks, expiry and cooldowns.
- Option A persona strategy with constrained task prompts.
- Historical offline replay and sandbox review; no production impersonation or live external channel.

### 18.2 Suggested services and persistence

Start as a modular monolith plus workers to avoid premature service boundaries:

```text
api/             event and sandbox-chat ingestion
scout/           normalization, dedupe, provenance
conductor/       room projection, gating, light allocation
hermano/         bid, revalidate, speak interfaces and model adapters
scheduler/       durable delayed jobs and worker leases
chat/            snapshots, streaming gateway, transactional outbox
policy/          consent, authorization, sensitive-event and grounding checks
evaluation/      causal replay, metrics, reviewer exports
```

Use a relational database for aggregates, transitions, outbox, and scheduled jobs; object storage for encrypted source artifacts only where policy permits. Per-room sequence allocation and row-level transitions are transactional. A queue can wake workers, but the database remains the recovery source of truth.

### 18.3 Delivery phases

1. **Policy and schemas:** consent/source registry, audit requirements, state machines, JSON Schema, privacy threat model.
2. **Deterministic simulation kernel:** fake clock, append-only log, room snapshots, Scout queue, expiry/deferral, offers/bids/grants/tasks, idempotency.
3. **Concurrency semantics:** independent delay sampler, leased scheduler, revalidation, immutable cutoffs, parallel stub generation, crossed-message tests.
4. **Model integration:** Option A structured bid/revalidation and streaming speech, constrained decoding, grounding gate, provenance display.
5. **Replay/evaluation:** import consented held-out windows, causal runner, baselines, metrics, reviewer UI/export.
6. **Sandbox hardening:** access controls, deletion drill, authorization revocation, load/fault tests, safety red-team review.

### 18.4 Required tests

- Unit tests for lifecycle legality, substantive versus light-gate schemas, expiry/backoff, delay sampling bounds, cooldowns, and policy decisions.
- Property tests for invariant preservation under reordered/duplicated delivery.
- Deterministic fake-clock tests for normal, crossed, covered-withdrawal, reaction, expiry, restart, and consent-revocation traces.
- Integration tests that freeze a prompt, inject a later message, and prove the prompt hash/input does not change.
- Contract tests proving Scout/Conductor cannot emit dialogue and grants cannot bypass bids.
- Outbox fault tests for crash before/after chat commit.
- Privacy tests for cross-room access, deletion lineage, source-scope revocation, and unsupported personal claims.
- Replay tests with future-data leakage checks and model/config version capture.

### 18.5 V1 release gate

Release only to the sandbox after all acceptance criteria in §3.1 are demonstrated, privacy/security review approves the data flow, each participant's active consent is verified, deletion and revocation drills pass, and offline results plus known weaknesses are documented. Human-likeness metrics inform review; they never override a grounding or consent failure.

## 19. Future extensions

Explicitly outside V1:

- rate-limited unsolicited interrupt bids;
- richer personal agenda, availability, and attention models;
- multiple chat channels and cross-channel knowledge boundaries;
- hierarchical or multiple Conductors;
- long-running internal memory with consolidation and deletion semantics;
- separate fictional story/dramaturgical mode;
- advanced adapter routing/composition and layer-localization research;
- learned, context-conditioned delay distributions;
- larger-scale fully parallel inference;
- image/audio/video Scout events and multimodal responses;
- autonomous browsing with source trust and injection defenses;
- endogenous events such as anniversaries or participant agenda reminders;
- participant-controlled real-time presence integrations.

Each extension must preserve authority, context-freezing, consent, and provenance invariants unless a new design decision explicitly supersedes them.

## 20. Open questions

1. What consented source volume per participant is sufficient for Option A without overfitting or identity leakage?
2. Which room features should be rules in V1, and which eventually merit learned calibration?
3. What configured delay families and bounds best approximate each group while respecting availability uncertainty?
4. How should a thread be represented when one message intentionally bridges several topics?
5. What predeclared effect size and latency budget justify moving from A to C or B?
6. When do complementary reactive multi-grants become spam, and should the limit vary by room intensity?
7. Which first-person statements count as personal factual claims versus stable preferences or obvious conversational opinions?
8. How should streaming partial output be handled if a severe policy revocation arrives mid-stream?
9. What participant-facing controls expose or edit persona data without creating a misleading promise of complete model deletion?
10. How should evaluation account for multiple equally plausible continuations rather than one historical future?
11. Can authorized presence/read signals be used ethically and usefully, or should V1 retain `availability=unknown`?
12. What is the minimum source retention needed to audit grounding while honoring minimization?

## 21. Decision log

| ID | Status | Decision | Rationale |
|---|---|---|---|
| D-001 | Settled | Scout observes/normalizes; it does not choose speakers or dialogue. | Prevents world observation from becoming centralized authorship. |
| D-002 | Settled | Conductor's first gate is substantive; final allocation gate is light. | Separates room readiness from participant-owned intent. |
| D-003 | Settled | Offers can target several Hermanos; bids are independent. | Preserves selective participation and group variation. |
| D-004 | Settled | New-topic offers grant only the strongest bidder; reactive offers may issue multiple soft grants. | Prevents coordinated-looking topic openings while preserving plausible overlap and crossed responses in ongoing conversation. |
| D-005 | Settled | Stochastic delay occurs before authoring; revalidation follows it. | Allows time to change the conversational action. |
| D-006 | Settled | Authorship context freezes when inference begins. | Prevents retroactive omniscience and yields causal replay. |
| D-007 | Settled | Inference streaming supplies typing latency; no artificial typing delay. | Avoids double-counting latency. |
| D-008 | Settled | Real-person personal facts require authorized grounding; modes are isolated. | Enforces consent and prevents fabricated personal experience. |
| D-009 | V1 choice | Use one persona model/adapter per Hermano with task-specific prompts. | Establishes the simplest baseline before decomposition. |
| D-010 | V1 choice | Use configured delay distributions and a durable transactional scheduler. | Makes timing testable without pretending learned distributions exist. |
| D-011 | V1 choice | Use an append-only room log, rebuildable projections, and an outbox. | Supports audit, replay, concurrency, and crash recovery. |
| D-012 | Open hypothesis | Separate attention/voice adapters may localize behavior. | Must be established by placement and composition ablations. |
| D-013 | Open hypothesis | A two-stage Hermano may improve interpretability/fidelity enough to offset latency. | Requires paired controlled evaluation against Option A. |
| D-014 | V1 choice | Use exactly-three-speaker SAMSum conversations as the first external reference corpus. | Supplies constructed messenger-style group dialogue without cloning the real Hermanos; source records remain labeled `human_constructed_fiction`. |
| D-015 | V1 choice | Live interaction contains the human user, Bot A, and Bot B. Room messages grant one floor to the strongest interested bot; direct replies select one addressee; explicit both-bot messages permit concurrent authorship; and one high-interest bot-to-bot follow-up may extend a human turn. | Makes conversational addressing visible, prevents automatic dual answers, and permits bounded authentic interaction between the bots. |
| D-016 | Deferred | Do not select corpus retention or deletion defaults yet. | The current hobby sandbox has no customers or real-person training corpus; lifecycle primitives remain mechanisms rather than a settled product policy. |
| D-017 | V1 choice | Interactive live-room transcripts remain only in Streamlit session memory unless a future user-initiated save control is added. | Live testing should not silently create a retained corpus; there is no database, file, cache, or automatic transcript write. |

This design intentionally centralizes floor scheduling while leaving participation and language with each Hermano. That boundary, together with causal timing and provenance, is the core constraint against which implementation choices must be tested.
