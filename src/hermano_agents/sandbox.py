"""End-to-end fictional sandbox runner using deterministic dummy personas."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hermano_agents.authoring import AuthoringService, InFlightGeneration
from hermano_agents.chat import (
    ChatService,
    CommittedMessage,
    OutputClaim,
    OutputClaimKind,
)
from hermano_agents.clock import FakeClock, require_utc
from hermano_agents.coordination import (
    Bid,
    BidDecision,
    ConfiguredDelaySampler,
    CoordinationService,
    Offer,
    OfferKind,
)
from hermano_agents.dummy_model import DummyPersona, DummyPersonaModel
from hermano_agents.event_log import RoomEvent, SQLiteRoomEventLog
from hermano_agents.scout_events import (
    Claim,
    ScoutEventTransitionService,
    ScoutObservation,
    SourceReference,
)


@dataclass(frozen=True)
class DummyScenario:
    room_id: str
    mode: str
    starts_at: datetime
    policy_version: str
    consent_version: str
    bid_window_ms: int
    cooldown_ms: int
    grant_ttl_ms: int
    delay_minimum_ms: int
    delay_maximum_ms: int
    delay_seed: str
    maximum_grants: int
    personas: tuple[DummyPersona, ...]
    observation: ScoutObservation
    offer_kind: OfferKind = OfferKind.NEW_THREAD
    thread_id: str | None = None
    trigger_message_id: str | None = None
    trigger_author_id: str | None = None
    trigger_author_name: str | None = None
    trigger_text: str | None = None
    followup_message_id: str | None = None
    followup_text: str | None = None
    closing_message_id: str | None = None
    closing_text: str | None = None

    def __post_init__(self) -> None:
        if self.mode != "fictional_sandbox":
            raise ValueError("dummy runner only accepts fictional_sandbox mode")
        require_utc(self.starts_at, "starts_at")
        if len(self.personas) < 1:
            raise ValueError("dummy scenario needs at least one persona")
        if len({persona.hermano_id for persona in self.personas}) != len(self.personas):
            raise ValueError("dummy persona IDs must be unique")
        for value in (
            self.bid_window_ms,
            self.cooldown_ms,
            self.grant_ttl_ms,
            self.maximum_grants,
        ):
            if value <= 0:
                raise ValueError("scenario timing and grant limits must be positive")
        if self.offer_kind == OfferKind.REACTIVE and any(
            not value
            for value in (
                self.thread_id,
                self.trigger_message_id,
                self.trigger_author_id,
                self.trigger_author_name,
                self.trigger_text,
            )
        ):
            raise ValueError("reactive dummy scenarios require complete trigger metadata")
        if bool(self.followup_message_id) != bool(self.followup_text):
            raise ValueError("followup_message_id and followup_text must be provided together")
        if bool(self.closing_message_id) != bool(self.closing_text):
            raise ValueError("closing_message_id and closing_text must be provided together")


@dataclass(frozen=True)
class SandboxResult:
    room_id: str
    messages: tuple[CommittedMessage, ...]
    events: tuple[RoomEvent, ...]
    bids: tuple[Bid, ...]

    def as_dict(self, *, include_timeline: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "room_id": self.room_id,
            "event_count": len(self.events),
            "bid_decisions": [
                {
                    "hermano_id": bid.hermano_id,
                    "decision": bid.decision.value,
                    "strength": bid.strength,
                }
                for bid in self.bids
            ],
            "messages": [
                {
                    "seq": message.seq,
                    "message_id": message.message_id,
                    "hermano_id": message.hermano_id,
                    "text": message.text,
                    "context_provenance": [
                        claim.provenance_id
                        for claim in message.claims
                        if claim.provenance_id is not None
                    ],
                }
                for message in self.messages
            ],
        }
        if include_timeline:
            result["timeline"] = [event.as_dict() for event in self.events]
        return result


class DummySandboxRunner:
    def __init__(
        self,
        scenario: DummyScenario,
        *,
        database: str | Path = ":memory:",
    ) -> None:
        self.scenario = scenario
        self.event_log = SQLiteRoomEventLog(database)
        self.clock = FakeClock(scenario.starts_at)
        self.delay_sampler = ConfiguredDelaySampler(
            minimum_ms=scenario.delay_minimum_ms,
            maximum_ms=scenario.delay_maximum_ms,
            seed=scenario.delay_seed,
            policy_version="dummy-configured-v1",
        )
        common = {
            "policy_version": scenario.policy_version,
            "consent_version": scenario.consent_version,
        }
        self.scout = ScoutEventTransitionService(self.event_log, self.clock, **common)
        self.coordination = CoordinationService(
            self.event_log,
            self.clock,
            delay_sampler=self.delay_sampler,
            maximum_grants_per_offer=scenario.maximum_grants,
            **common,
        )
        self.authoring = AuthoringService(
            self.event_log,
            self.clock,
            delay_sampler=self.delay_sampler,
            maximum_grants_per_offer=scenario.maximum_grants,
            **common,
        )
        self.chat = ChatService(
            self.event_log,
            self.clock,
            delay_sampler=self.delay_sampler,
            maximum_grants_per_offer=scenario.maximum_grants,
            **common,
        )
        self.models = {
            persona.hermano_id: DummyPersonaModel(persona) for persona in scenario.personas
        }

    def close(self) -> None:
        self.event_log.close()

    def __enter__(self) -> DummySandboxRunner:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def run(self) -> SandboxResult:
        scenario = self.scenario
        messages: list[CommittedMessage] = []
        if scenario.offer_kind == OfferKind.NEW_THREAD:
            observed = self.scout.observe(
                scenario.room_id,
                scenario.observation,
                idempotency_key="demo:observe",
            )
            self.scout.normalize(
                scenario.room_id,
                observed.event_id,
                idempotency_key="demo:normalize",
            )
            queued = self.scout.queue(
                scenario.room_id,
                observed.event_id,
                idempotency_key="demo:queue",
            )
            self.clock.advance(timedelta(seconds=1))
            offer = self.coordination.create_new_thread_offer(
                scenario.room_id,
                queued.event_id,
                recipient_ids=tuple(self.models),
                bid_window=timedelta(milliseconds=scenario.bid_window_ms),
                cooldown=timedelta(milliseconds=scenario.cooldown_ms),
                room_gate_reason_codes=("LOW_PACE", "EVENT_FRESH"),
                idempotency_key="demo:offer",
            )
        else:
            assert scenario.trigger_message_id is not None
            assert scenario.trigger_text is not None
            trigger = self._commit_human_message(
                message_id=scenario.trigger_message_id,
                text=scenario.trigger_text,
                idempotency_key="demo:trigger",
            )
            messages.append(trigger)
            self.clock.advance(timedelta(seconds=1))
            assert scenario.trigger_message_id is not None
            assert scenario.thread_id is not None
            offer = self.coordination.create_reactive_offer(
                scenario.room_id,
                trigger_message_id=scenario.trigger_message_id,
                thread_id=scenario.thread_id,
                recipient_ids=tuple(self.models),
                bid_window=timedelta(milliseconds=scenario.bid_window_ms),
                cooldown=timedelta(milliseconds=scenario.cooldown_ms),
                room_gate_reason_codes=("DIRECT_QUESTION", "ACTIVE_THREAD"),
                idempotency_key="demo:offer",
            )

        bids = self._record_bids(
            offer,
            recipient_ids=tuple(self.models),
            trigger_text=scenario.trigger_text,
            key_prefix="demo",
        )
        messages.extend(
            self._author_responses(
                offer,
                bids,
                key_prefix="demo",
                selection_limit=(
                    1 if offer.kind == OfferKind.NEW_THREAD else scenario.maximum_grants
                ),
            )
        )

        if scenario.offer_kind == OfferKind.REACTIVE and scenario.followup_message_id:
            assert scenario.followup_text is not None
            ana_message = next(
                message for message in messages if message.hermano_id == "hermano_ana"
            )
            self.clock.advance(timedelta(seconds=2))
            followup = self._commit_human_message(
                message_id=scenario.followup_message_id,
                text=scenario.followup_text,
                idempotency_key="demo:followup:trigger",
                reply_to_message_id=ana_message.message_id,
            )
            messages.append(followup)
            self.clock.advance(timedelta(seconds=1))
            assert scenario.thread_id is not None
            followup_offer = self.coordination.create_reactive_offer(
                scenario.room_id,
                trigger_message_id=followup.message_id,
                thread_id=scenario.thread_id,
                recipient_ids=("hermano_ana",),
                bid_window=timedelta(milliseconds=scenario.bid_window_ms),
                cooldown=timedelta(milliseconds=scenario.cooldown_ms),
                room_gate_reason_codes=("DIRECT_ADDRESS", "ACTIVE_THREAD"),
                idempotency_key="demo:followup:offer",
            )
            followup_bids = self._record_bids(
                followup_offer,
                recipient_ids=("hermano_ana",),
                trigger_text=followup.text,
                key_prefix="demo:followup",
            )
            bids.extend(followup_bids)
            followup_responses = self._author_responses(
                followup_offer,
                followup_bids,
                key_prefix="demo:followup",
                selection_limit=1,
                followup=True,
            )
            messages.extend(followup_responses)
            if scenario.closing_message_id:
                assert scenario.closing_text is not None
                self.clock.advance(timedelta(seconds=2))
                messages.append(
                    self._commit_human_message(
                        message_id=scenario.closing_message_id,
                        text=scenario.closing_text,
                        idempotency_key="demo:closing",
                        reply_to_message_id=followup_responses[-1].message_id,
                    )
                )

        return SandboxResult(
            room_id=scenario.room_id,
            messages=tuple(messages),
            events=self.event_log.events(scenario.room_id),
            bids=tuple(bids),
        )

    def _record_bids(
        self,
        offer: Offer,
        *,
        recipient_ids: tuple[str, ...],
        trigger_text: str | None,
        key_prefix: str,
    ) -> list[Bid]:
        bids: list[Bid] = []
        for hermano_id in recipient_ids:
            model = self.models[hermano_id]
            self.clock.advance(timedelta(milliseconds=10))
            if offer.kind == OfferKind.NEW_THREAD:
                output = model.decide_bid(self.scenario.observation)
            else:
                assert trigger_text is not None
                output = model.decide_reactive_bid(
                    trigger_text,
                    self.scenario.observation,
                )
            bid = self.coordination.record_bid(
                self.scenario.room_id,
                offer.offer_id,
                hermano_id=hermano_id,
                decision=output.decision,
                action_class=output.action_class,
                strength=output.strength,
                reason_codes=output.reason_codes,
                coarse_intent=output.coarse_intent,
                redundancy_key=output.redundancy_key,
                idempotency_key=f"{key_prefix}:bid:{hermano_id}",
            )
            bids.append(bid)
        return bids

    def _author_responses(
        self,
        offer: Offer,
        bids: list[Bid],
        *,
        key_prefix: str,
        selection_limit: int,
        followup: bool = False,
    ) -> list[CommittedMessage]:
        scenario = self.scenario
        self.clock.set(offer.bid_deadline)
        eligible = sorted(
            (bid for bid in bids if bid.decision == BidDecision.BID),
            key=lambda bid: (-float(bid.strength or 0), bid.hermano_id),
        )
        selected = eligible[:selection_limit]
        allocation = self.coordination.allocate(
            scenario.room_id,
            offer.offer_id,
            selected_bid_ids=tuple(bid.bid_id for bid in selected),
            grant_ttl=timedelta(milliseconds=scenario.grant_ttl_ms),
            allocation_reason_codes=("FRESH", "CAPACITY_AVAILABLE"),
            idempotency_key=f"{key_prefix}:allocation",
        )

        started: list[InFlightGeneration] = []
        for grant in sorted(
            allocation.grants,
            key=lambda item: (item.task.scheduled_for, item.hermano_id),
        ):
            if self.clock.now() < grant.task.scheduled_for:
                self.clock.set(grant.task.scheduled_for)
            worker_id = f"dummy-worker:{grant.hermano_id}"
            claim = self.authoring.claim_due_task(
                scenario.room_id,
                grant.task.task_id,
                worker_id=worker_id,
                lease_duration=timedelta(minutes=5),
                idempotency_key=f"{key_prefix}:claim:{grant.hermano_id}",
            )
            model = self.models[grant.hermano_id]
            current = self.event_log.snapshot(scenario.room_id)
            if offer.kind == OfferKind.NEW_THREAD:
                decision = model.revalidate(
                    current,
                    inspiration_cutoff_seq=offer.inspiration_context_ref.seq,
                )
            else:
                decision = model.revalidate_reactive(
                    current,
                    inspiration_cutoff_seq=offer.inspiration_context_ref.seq,
                )
            revalidation = self.authoring.revalidate(
                scenario.room_id,
                claim.task_id,
                worker_id=worker_id,
                decision=decision.decision,
                reason_codes=decision.reason_codes,
                target_thread_id=offer.thread_id,
                target_message_id=offer.trigger_message_id,
                model_version=(
                    model.model_version
                    if decision.decision.value in {"start_thread", "bridge", "reply"}
                    else None
                ),
                prompt_template_version=(
                    model.prompt_template_version
                    if decision.decision.value in {"start_thread", "bridge", "reply"}
                    else None
                ),
                idempotency_key=f"{key_prefix}:revalidate:{grant.hermano_id}",
            )
            if revalidation.prepared_generation is None:
                continue
            started.append(
                self.authoring.begin_generation(
                    scenario.room_id,
                    claim.task_id,
                    worker_id=worker_id,
                    idempotency_key=f"{key_prefix}:start:{grant.hermano_id}",
                )
            )

        messages: list[CommittedMessage] = []
        for generation in reversed(started):
            model = self.models[generation.hermano_id]
            draft = (
                model.stream_speech(scenario.observation)
                if offer.kind == OfferKind.NEW_THREAD
                else model.stream_reactive_speech(followup=followup)
            )
            self.clock.advance(timedelta(milliseconds=100))
            self.chat.complete_generation(
                scenario.room_id,
                generation.generation_id,
                text=draft.text,
                claims=draft.claims,
                idempotency_key=f"{key_prefix}:complete:{generation.hermano_id}",
            )
            self.clock.advance(timedelta(milliseconds=1))
            messages.append(
                self.chat.commit_message(
                    scenario.room_id,
                    generation.generation_id,
                    idempotency_key=f"{key_prefix}:commit:{generation.hermano_id}",
                )
            )
        return messages

    def _commit_human_message(
        self,
        *,
        message_id: str,
        text: str,
        idempotency_key: str,
        reply_to_message_id: str | None = None,
    ) -> CommittedMessage:
        scenario = self.scenario
        assert scenario.trigger_author_id is not None
        claims = tuple(
            OutputClaim(
                text=fact.claim,
                kind=OutputClaimKind.EXTERNAL_FACT,
                provenance_id=fact.provenance_id,
            )
            for fact in scenario.observation.facts
            if fact.claim in text
        )
        event = self.event_log.append(
            event_id=f"log_{message_id}",
            room_id=scenario.room_id,
            kind="chat.message_committed",
            aggregate_id="human_input",
            occurred_at=self.clock.now(),
            payload={
                "message_id": message_id,
                "generation_id": f"human_input:{message_id}",
                "hermano_id": scenario.trigger_author_id,
                "text": text,
                "claims": [
                    {
                        "text": claim.text,
                        "kind": claim.kind.value,
                        "provenance_id": claim.provenance_id,
                    }
                    for claim in claims
                ],
                "emitted_at": self.clock.now().isoformat(),
                "outbox_key": f"ingress:{message_id}",
                "thread_id": scenario.thread_id,
                "reply_to_message_id": reply_to_message_id,
                "related_event_id": None,
            },
            policy_version=scenario.policy_version,
            consent_version=scenario.consent_version,
            idempotency_key=idempotency_key,
        )
        return CommittedMessage(
            message_id=message_id,
            room_id=scenario.room_id,
            seq=event.seq,
            generation_id=f"human_input:{message_id}",
            hermano_id=scenario.trigger_author_id,
            text=text,
            claims=claims,
            emitted_at=event.occurred_at,
            outbox_key=f"ingress:{message_id}",
            policy_version=scenario.policy_version,
            consent_version=scenario.consent_version,
            thread_id=scenario.thread_id,
            reply_to_message_id=reply_to_message_id,
        )


def load_dummy_scenario(path: str | Path) -> DummyScenario:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    starts_at = datetime.fromisoformat(data["starts_at"])
    event = data["event"]
    return DummyScenario(
        room_id=data["room_id"],
        mode=data["mode"],
        starts_at=starts_at,
        policy_version=data["policy_version"],
        consent_version=data["consent_version"],
        bid_window_ms=data["timing"]["bid_window_ms"],
        cooldown_ms=data["timing"]["cooldown_ms"],
        grant_ttl_ms=data["timing"]["grant_ttl_ms"],
        delay_minimum_ms=data["timing"]["delay_minimum_ms"],
        delay_maximum_ms=data["timing"]["delay_maximum_ms"],
        delay_seed=data["timing"]["delay_seed"],
        maximum_grants=data["maximum_grants"],
        personas=tuple(
            DummyPersona(
                hermano_id=persona["hermano_id"],
                display_name=persona["display_name"],
                interest_keywords=tuple(persona["interest_keywords"]),
                bid_strength=persona["bid_strength"],
                voice_prefix=persona["voice_prefix"],
                consented=persona["consented"],
            )
            for persona in data["personas"]
        ),
        observation=ScoutObservation(
            kind=event["kind"],
            title=event["title"],
            summary=event["summary"],
            facts=tuple(Claim(**fact) for fact in event["facts"]),
            observed_at=datetime.fromisoformat(event["observed_at"]),
            source_published_at=datetime.fromisoformat(event["source_published_at"]),
            ingested_at=datetime.fromisoformat(event["ingested_at"]),
            expires_at=datetime.fromisoformat(event["expires_at"]),
            dedupe_key=event["dedupe_key"],
            sensitivity=event["sensitivity"],
            source_refs=tuple(SourceReference(**source) for source in event["source_refs"]),
            revision=event["revision"],
        ),
        offer_kind=OfferKind(data.get("offer_kind", OfferKind.NEW_THREAD.value)),
        thread_id=data.get("thread", {}).get("thread_id"),
        trigger_message_id=data.get("thread", {}).get("trigger_message_id"),
        trigger_author_id=data.get("thread", {}).get("trigger_author_id"),
        trigger_author_name=data.get("thread", {}).get("trigger_author_name"),
        trigger_text=data.get("thread", {}).get("trigger_text"),
        followup_message_id=data.get("thread", {}).get("followup_message_id"),
        followup_text=data.get("thread", {}).get("followup_text"),
        closing_message_id=data.get("thread", {}).get("closing_message_id"),
        closing_text=data.get("thread", {}).get("closing_text"),
    )
