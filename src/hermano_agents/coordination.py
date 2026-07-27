"""Conductor offers, Hermano bids, and atomic soft-grant allocation."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Protocol

from hermano_agents.clock import Clock
from hermano_agents.event_log import IdempotencyConflict, RoomEvent, SQLiteRoomEventLog
from hermano_agents.policy import PolicyRegistry
from hermano_agents.room_features import RoomGateService
from hermano_agents.scout_events import (
    InvalidScoutTransition,
    ScoutEventState,
    ScoutEventTransitionService,
)


class InvalidCoordinationDecision(RuntimeError):
    """An offer, bid, or allocation violates the coordination contract."""


class OfferKind(str, Enum):
    NEW_THREAD = "new_thread"
    REACTIVE = "reactive"


class BidDecision(str, Enum):
    BID = "bid"
    PASS = "pass"
    DEFER = "defer"


class BidActionClass(str, Enum):
    START_OR_BRIDGE = "start_or_bridge"
    RESPOND_OR_REACT = "respond_or_react"


@dataclass(frozen=True)
class ContextReference:
    room_id: str
    seq: int
    content_hash: str


@dataclass(frozen=True)
class Offer:
    offer_id: str
    room_id: str
    kind: OfferKind
    event_id: str | None
    trigger_message_id: str | None
    thread_id: str | None
    inspiration_context_ref: ContextReference
    recipient_ids: tuple[str, ...]
    room_gate_reason_codes: tuple[str, ...]
    created_at: datetime
    bid_deadline: datetime
    do_not_reoffer_before: datetime
    policy_version: str
    consent_version: str


@dataclass(frozen=True)
class Bid:
    bid_id: str
    room_id: str
    offer_id: str
    hermano_id: str
    decision: BidDecision
    action_class: BidActionClass | None
    strength: float | None
    reason_codes: tuple[str, ...]
    coarse_intent: str | None
    redundancy_key: str | None
    inspiration_context_ref: ContextReference
    created_at: datetime
    policy_version: str
    consent_version: str


@dataclass(frozen=True)
class AuthoringTask:
    task_id: str
    sampled_delay_ms: int
    delay_policy_version: str
    scheduled_for: datetime
    idempotency_key: str


@dataclass(frozen=True)
class SoftGrant:
    grant_id: str
    bid_id: str
    event_id: str | None
    hermano_id: str
    granted_at: datetime
    grant_expires_at: datetime
    allocation_reason_codes: tuple[str, ...]
    task: AuthoringTask


@dataclass(frozen=True)
class Allocation:
    allocation_id: str
    room_id: str
    offer_id: str
    allocation_context_ref: ContextReference
    grants: tuple[SoftGrant, ...]
    not_granted_bid_ids: tuple[str, ...]
    timed_out_hermano_ids: tuple[str, ...]
    created_at: datetime
    policy_version: str
    consent_version: str


class DelaySampler(Protocol):
    """Samples one independent, configured pre-authoring delay per grant."""

    @property
    def policy_version(self) -> str:
        """Return the version recorded with every scheduled task."""

    def sample_delay_ms(
        self, *, grant_id: str, hermano_id: str, action_class: BidActionClass
    ) -> int:
        """Return a non-negative delay in milliseconds."""


@dataclass(frozen=True)
class ConfiguredDelaySampler:
    """Deterministic hash sampler over a configured inclusive range."""

    minimum_ms: int
    maximum_ms: int
    seed: str
    policy_version: str = "configured-v1"

    def __post_init__(self) -> None:
        if self.minimum_ms < 0 or self.maximum_ms < self.minimum_ms:
            raise ValueError("delay bounds must satisfy 0 <= minimum_ms <= maximum_ms")
        if not self.seed or not self.policy_version:
            raise ValueError("seed and policy_version must not be blank")

    def sample_delay_ms(
        self, *, grant_id: str, hermano_id: str, action_class: BidActionClass
    ) -> int:
        width = self.maximum_ms - self.minimum_ms + 1
        encoded = json.dumps(
            [self.seed, grant_id, hermano_id, action_class.value], separators=(",", ":")
        ).encode()
        value = int.from_bytes(hashlib.sha256(encoded).digest()[:8], "big")
        return self.minimum_ms + (value % width)


class CoordinationService:
    """Enforces the Scout/Conductor/Hermano authority boundaries."""

    def __init__(
        self,
        event_log: SQLiteRoomEventLog,
        clock: Clock,
        *,
        policy_version: str,
        consent_version: str,
        delay_sampler: DelaySampler,
        maximum_grants_per_offer: int = 2,
        room_gate: RoomGateService | None = None,
        policy_registry: PolicyRegistry,
    ) -> None:
        if not policy_version.strip() or not consent_version.strip():
            raise ValueError("policy_version and consent_version must not be blank")
        if maximum_grants_per_offer < 1:
            raise ValueError("maximum_grants_per_offer must be positive")
        self._event_log = event_log
        self._clock = clock
        self._policy_version = policy_version
        self._consent_version = consent_version
        self._delay_sampler = delay_sampler
        self._maximum_grants_per_offer = maximum_grants_per_offer
        self._room_gate = room_gate or RoomGateService(event_log, clock)
        self._policy_registry = policy_registry
        self._scout_events = ScoutEventTransitionService(
            event_log,
            clock,
            policy_version=policy_version,
            consent_version=consent_version,
            policy_registry=policy_registry,
        )

    def create_new_thread_offer(
        self,
        room_id: str,
        event_id: str,
        *,
        recipient_ids: Iterable[str],
        bid_window: timedelta,
        cooldown: timedelta,
        room_gate_reason_codes: Iterable[str],
        idempotency_key: str,
    ) -> Offer:
        recipients = tuple(recipient_ids)
        reasons = _reason_codes(room_gate_reason_codes)
        if not recipients or any(not recipient.strip() for recipient in recipients):
            raise ValueError("at least one non-blank recipient is required")
        if len(set(recipients)) != len(recipients):
            raise ValueError("offer recipients must be unique")
        if bid_window <= timedelta(0) or cooldown <= timedelta(0):
            raise ValueError("bid_window and cooldown must be positive")
        self._require_recipient_consent(room_id, recipients)

        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            payload = prior.as_dict()["payload"]
            expected = {
                "event_id": event_id,
                "recipient_ids": list(recipients),
                "room_gate_reason_codes": list(reasons),
                "bid_window_ms": _milliseconds(bid_window),
                "cooldown_ms": _milliseconds(cooldown),
            }
            _require_retry_match(prior, "conductor.offer_created", event_id, expected)
            return _offer_from_event(prior)

        scout_event = self._scout_events.get(room_id, event_id)
        if scout_event.state != ScoutEventState.QUEUED:
            raise InvalidScoutTransition("only a queued Scout event can receive a new-thread offer")
        self._require_versions(scout_event.policy_version, scout_event.consent_version)
        now = self._clock.now()
        if now >= scout_event.observation.expires_at:
            raise InvalidCoordinationDecision("expired event cannot receive an offer")
        gate = self._room_gate.assess_offer(
            room_id,
            offer_kind=OfferKind.NEW_THREAD.value,
        )
        if not gate.allowed:
            raise InvalidCoordinationDecision(
                f"substantive room gate denied offer: {', '.join(gate.reason_codes)}"
            )
        snapshot = self._event_log.snapshot(room_id)
        offer_id = _stable_id("offer", room_id, idempotency_key)
        bid_deadline = now + bid_window
        payload = {
            "from_state": ScoutEventState.QUEUED.value,
            "to_state": ScoutEventState.OFFERED.value,
            "reason_codes": list(reasons),
            "offer_id": offer_id,
            "offer_kind": OfferKind.NEW_THREAD.value,
            "event_id": event_id,
            "recipient_ids": list(recipients),
            "allowed_decisions": [decision.value for decision in BidDecision],
            "room_gate_reason_codes": list(reasons),
            "room_gate_assessment": gate.as_dict(),
            "inspiration_context_ref": _context_dict(
                ContextReference(room_id, snapshot.seq, snapshot.content_hash)
            ),
            "created_at": now.isoformat(),
            "bid_deadline": bid_deadline.isoformat(),
            "do_not_reoffer_before": (now + cooldown).isoformat(),
            "bid_window_ms": _milliseconds(bid_window),
            "cooldown_ms": _milliseconds(cooldown),
        }
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="conductor.offer_created",
            aggregate_id=event_id,
            occurred_at=now,
            payload=payload,
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _offer_from_event(event)

    def create_reactive_offer(
        self,
        room_id: str,
        *,
        trigger_message_id: str,
        thread_id: str,
        recipient_ids: Iterable[str],
        bid_window: timedelta,
        cooldown: timedelta,
        room_gate_reason_codes: Iterable[str],
        idempotency_key: str,
    ) -> Offer:
        recipients = tuple(recipient_ids)
        reasons = _reason_codes(room_gate_reason_codes)
        if not trigger_message_id.strip() or not thread_id.strip():
            raise ValueError("trigger_message_id and thread_id must not be blank")
        if not recipients or any(not recipient.strip() for recipient in recipients):
            raise ValueError("at least one non-blank recipient is required")
        if len(set(recipients)) != len(recipients):
            raise ValueError("offer recipients must be unique")
        if bid_window <= timedelta(0) or cooldown <= timedelta(0):
            raise ValueError("bid_window and cooldown must be positive")
        self._require_recipient_consent(room_id, recipients)

        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            expected = {
                "trigger_message_id": trigger_message_id,
                "thread_id": thread_id,
                "recipient_ids": list(recipients),
                "room_gate_reason_codes": list(reasons),
                "bid_window_ms": _milliseconds(bid_window),
                "cooldown_ms": _milliseconds(cooldown),
            }
            _require_retry_match(
                prior,
                "conductor.offer_created",
                trigger_message_id,
                expected,
            )
            return _offer_from_event(prior)

        trigger = next(
            (
                event
                for event in self._event_log.events(room_id)
                if event.kind == "chat.message_committed"
                and event.payload["message_id"] == trigger_message_id
            ),
            None,
        )
        if trigger is None:
            raise InvalidCoordinationDecision("reactive offer requires a committed trigger message")
        self._require_versions(trigger.policy_version, trigger.consent_version)
        now = self._clock.now()
        cooled_down = self._reactive_cooldown_recipients(
            room_id,
            trigger_message_id=trigger_message_id,
            recipient_ids=recipients,
            now=now,
        )
        if cooled_down:
            raise InvalidCoordinationDecision(
                f"reactive offer cooldown is active for {', '.join(cooled_down)}"
            )
        gate = self._room_gate.assess_offer(
            room_id,
            offer_kind=OfferKind.REACTIVE.value,
        )
        if not gate.allowed:
            raise InvalidCoordinationDecision(
                f"substantive room gate denied offer: {', '.join(gate.reason_codes)}"
            )
        snapshot = self._event_log.snapshot(room_id)
        offer_id = _stable_id("offer", room_id, idempotency_key)
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="conductor.offer_created",
            aggregate_id=trigger_message_id,
            occurred_at=now,
            payload={
                "offer_id": offer_id,
                "offer_kind": OfferKind.REACTIVE.value,
                "event_id": None,
                "trigger_message_id": trigger_message_id,
                "thread_id": thread_id,
                "recipient_ids": list(recipients),
                "allowed_decisions": [decision.value for decision in BidDecision],
                "room_gate_reason_codes": list(reasons),
                "room_gate_assessment": gate.as_dict(),
                "inspiration_context_ref": _context_dict(
                    ContextReference(room_id, snapshot.seq, snapshot.content_hash)
                ),
                "created_at": now.isoformat(),
                "bid_deadline": (now + bid_window).isoformat(),
                "do_not_reoffer_before": (now + cooldown).isoformat(),
                "bid_window_ms": _milliseconds(bid_window),
                "cooldown_ms": _milliseconds(cooldown),
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _offer_from_event(event)

    def record_bid(
        self,
        room_id: str,
        offer_id: str,
        *,
        hermano_id: str,
        decision: BidDecision,
        reason_codes: Iterable[str],
        idempotency_key: str,
        action_class: BidActionClass | None = None,
        strength: float | None = None,
        coarse_intent: str | None = None,
        redundancy_key: str | None = None,
    ) -> Bid:
        reasons = _reason_codes(reason_codes)
        if not hermano_id.strip():
            raise ValueError("hermano_id must not be blank")
        if decision == BidDecision.BID:
            if action_class is None or strength is None or not coarse_intent:
                raise ValueError("a bid requires action_class, strength, and coarse_intent")
            if not 0 <= strength <= 1:
                raise ValueError("bid strength must be between zero and one")
            if (
                coarse_intent != coarse_intent.strip()
                or "\n" in coarse_intent
                or len(coarse_intent) > 280
            ):
                raise ValueError("coarse_intent must be one trimmed line of at most 280 characters")
        elif any(
            value is not None for value in (action_class, strength, coarse_intent, redundancy_key)
        ):
            raise ValueError("pass and defer decisions cannot include bid intent fields")

        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        command = {
            "offer_id": offer_id,
            "hermano_id": hermano_id,
            "decision": decision.value,
            "action_class": None if action_class is None else action_class.value,
            "strength": strength,
            "reason_codes": list(reasons),
            "coarse_intent": coarse_intent,
            "redundancy_key": redundancy_key,
        }
        if prior is not None:
            _require_retry_match(prior, "hermano.bid_recorded", offer_id, command)
            return _bid_from_event(prior)

        offer = self.get_offer(room_id, offer_id)
        self._require_versions(offer.policy_version, offer.consent_version)
        if hermano_id not in offer.recipient_ids:
            raise InvalidCoordinationDecision("only an offer recipient may respond")
        self._policy_registry.require_consent(
            room_id,
            hermano_id,
            self._consent_version,
            purpose="simulation",
        )
        allowed_action = (
            BidActionClass.START_OR_BRIDGE
            if offer.kind == OfferKind.NEW_THREAD
            else BidActionClass.RESPOND_OR_REACT
        )
        if action_class is not None and action_class != allowed_action:
            raise InvalidCoordinationDecision("action class is not allowed by this offer")
        now = self._clock.now()
        if now <= offer.created_at:
            raise InvalidCoordinationDecision("bid must be recorded after the offer")
        if now > offer.bid_deadline:
            raise InvalidCoordinationDecision("bid deadline has passed")
        if self._bid_for_hermano(room_id, offer_id, hermano_id) is not None:
            raise InvalidCoordinationDecision("Hermano already responded to this offer")

        bid_id = _stable_id("bid", room_id, idempotency_key)
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="hermano.bid_recorded",
            aggregate_id=offer_id,
            occurred_at=now,
            payload={
                **command,
                "bid_id": bid_id,
                "inspiration_context_ref": _context_dict(offer.inspiration_context_ref),
                "created_at": now.isoformat(),
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _bid_from_event(event)

    def allocate(
        self,
        room_id: str,
        offer_id: str,
        *,
        selected_bid_ids: Iterable[str],
        grant_ttl: timedelta,
        allocation_reason_codes: Iterable[str],
        idempotency_key: str,
    ) -> Allocation:
        selected_ids = tuple(selected_bid_ids)
        reasons = _reason_codes(allocation_reason_codes)
        if len(set(selected_ids)) != len(selected_ids):
            raise ValueError("selected_bid_ids must be unique")
        if len(selected_ids) > self._maximum_grants_per_offer:
            raise InvalidCoordinationDecision("selection exceeds the offer grant budget")
        if grant_ttl <= timedelta(0):
            raise ValueError("grant_ttl must be positive")

        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        command = {
            "offer_id": offer_id,
            "selected_bid_ids": list(selected_ids),
            "allocation_reason_codes": list(reasons),
            "grant_ttl_ms": _milliseconds(grant_ttl),
        }
        if prior is not None:
            _require_retry_match(prior, "conductor.allocation_recorded", offer_id, command)
            return _allocation_from_event(prior)

        offer = self.get_offer(room_id, offer_id)
        self._require_versions(offer.policy_version, offer.consent_version)
        now = self._clock.now()
        if now < offer.bid_deadline:
            raise InvalidCoordinationDecision("allocation must wait for the bid deadline")
        if self._allocation_for_offer(room_id, offer_id) is not None:
            raise InvalidCoordinationDecision("offer has already been allocated")

        all_bids = self.bids_for_offer(room_id, offer_id)
        bids_by_id = {bid.bid_id: bid for bid in all_bids}
        try:
            selected = tuple(bids_by_id[bid_id] for bid_id in selected_ids)
        except KeyError as error:
            raise InvalidCoordinationDecision(f"unknown selected bid {error.args[0]!r}") from error
        if any(bid.decision != BidDecision.BID for bid in selected):
            raise InvalidCoordinationDecision("only actual bids can receive grants")
        self._require_recipient_consent(
            room_id,
            tuple(bid.hermano_id for bid in selected),
        )
        if offer.kind == OfferKind.NEW_THREAD:
            if len(selected) > 1:
                raise InvalidCoordinationDecision(
                    "new-thread offers permit only one initiating grant"
                )
            eligible = sorted(
                (bid for bid in all_bids if bid.decision == BidDecision.BID),
                key=lambda bid: (
                    -float(bid.strength or 0),
                    bid.created_at,
                    bid.hermano_id,
                ),
            )
            if selected and (not eligible or selected[0].bid_id != eligible[0].bid_id):
                raise InvalidCoordinationDecision(
                    "new-thread grant must go to the strongest bidder"
                )
        redundancy_keys = tuple(
            bid.redundancy_key for bid in selected if bid.redundancy_key is not None
        )
        if len(set(redundancy_keys)) != len(redundancy_keys):
            raise InvalidCoordinationDecision("redundant openings cannot both receive grants")

        gate = self._room_gate.assess_allocation(
            room_id,
            offer_kind=offer.kind.value,
            inspiration_seq=offer.inspiration_context_ref.seq,
            selected_count=len(selected),
        )
        if not gate.allowed:
            raise InvalidCoordinationDecision(
                f"light allocation gate denied grants: {', '.join(gate.reason_codes)}"
            )
        snapshot = self._event_log.snapshot(room_id)
        allocation_id = _stable_id("allocation", room_id, idempotency_key)
        hard_grant_expiry = now + grant_ttl
        if offer.kind == OfferKind.NEW_THREAD:
            assert offer.event_id is not None
            scout_event = self._scout_events.get(room_id, offer.event_id)
            if now >= scout_event.observation.expires_at:
                raise InvalidCoordinationDecision("expired event cannot receive grants")
            hard_grant_expiry = min(
                hard_grant_expiry,
                scout_event.observation.expires_at,
            )
        grants: list[dict[str, Any]] = []
        for bid in selected:
            assert bid.action_class is not None
            grant_id = _stable_id("grant", allocation_id, bid.bid_id)
            delay_ms = self._delay_sampler.sample_delay_ms(
                grant_id=grant_id,
                hermano_id=bid.hermano_id,
                action_class=bid.action_class,
            )
            if delay_ms < 0:
                raise InvalidCoordinationDecision("delay sampler returned a negative delay")
            scheduled_for = now + timedelta(milliseconds=delay_ms)
            if scheduled_for > hard_grant_expiry:
                raise InvalidCoordinationDecision("sampled delay exceeds the grant lifetime")
            grants.append(
                {
                    "grant_id": grant_id,
                    "bid_id": bid.bid_id,
                    "event_id": offer.event_id,
                    "hermano_id": bid.hermano_id,
                    "granted_at": now.isoformat(),
                    "grant_expires_at": hard_grant_expiry.isoformat(),
                    "revocable": True,
                    "allocation_reason_codes": ["VALID_BID", "CAPACITY_AVAILABLE"],
                    "task": {
                        "task_id": _stable_id("task", grant_id, "author"),
                        "sampled_delay_ms": delay_ms,
                        "delay_policy_version": self._delay_sampler.policy_version,
                        "scheduled_for": scheduled_for.isoformat(),
                        "timer_semantics": "persist_utc_derive_process_monotonic",
                        "attempt": 0,
                        "lease_owner": None,
                        "idempotency_key": f"author:{grant_id}",
                    },
                }
            )
        responded = {bid.hermano_id for bid in all_bids}
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="conductor.allocation_recorded",
            aggregate_id=offer_id,
            occurred_at=now,
            payload={
                **command,
                "allocation_id": allocation_id,
                "allocation_context_ref": _context_dict(
                    ContextReference(room_id, snapshot.seq, snapshot.content_hash)
                ),
                "allocation_gate_assessment": gate.as_dict(),
                "grants": grants,
                "not_granted_bid_ids": [
                    bid.bid_id for bid in all_bids if bid.bid_id not in selected_ids
                ],
                "timed_out_hermano_ids": [
                    hermano_id for hermano_id in offer.recipient_ids if hermano_id not in responded
                ],
                "created_at": now.isoformat(),
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _allocation_from_event(event)

    def get_offer(self, room_id: str, offer_id: str) -> Offer:
        for event in self._event_log.events(room_id):
            if event.kind == "conductor.offer_created" and event.payload["offer_id"] == offer_id:
                return _offer_from_event(event)
        raise KeyError(f"unknown offer {offer_id!r} in room {room_id!r}")

    def bids_for_offer(self, room_id: str, offer_id: str) -> tuple[Bid, ...]:
        return tuple(
            _bid_from_event(event)
            for event in self._event_log.events(room_id, aggregate_id=offer_id)
            if event.kind == "hermano.bid_recorded"
        )

    def grant_for_task(self, room_id: str, task_id: str) -> tuple[Offer, Allocation, SoftGrant]:
        for event in self._event_log.events(room_id):
            if event.kind != "conductor.allocation_recorded":
                continue
            allocation = _allocation_from_event(event)
            for grant in allocation.grants:
                if grant.task.task_id == task_id:
                    return self.get_offer(room_id, allocation.offer_id), allocation, grant
        raise KeyError(f"unknown authoring task {task_id!r} in room {room_id!r}")

    def _bid_for_hermano(self, room_id: str, offer_id: str, hermano_id: str) -> Bid | None:
        return next(
            (bid for bid in self.bids_for_offer(room_id, offer_id) if bid.hermano_id == hermano_id),
            None,
        )

    def _allocation_for_offer(self, room_id: str, offer_id: str) -> Allocation | None:
        return next(
            (
                _allocation_from_event(event)
                for event in self._event_log.events(room_id, aggregate_id=offer_id)
                if event.kind == "conductor.allocation_recorded"
            ),
            None,
        )

    def _require_versions(self, policy_version: str, consent_version: str) -> None:
        if policy_version != self._policy_version or consent_version != self._consent_version:
            raise InvalidCoordinationDecision(
                "coordination policy and consent versions must match the aggregate"
            )

    def _require_recipient_consent(
        self,
        room_id: str,
        recipient_ids: Iterable[str],
    ) -> None:
        for hermano_id in recipient_ids:
            self._policy_registry.require_consent(
                room_id,
                hermano_id,
                self._consent_version,
                purpose="simulation",
            )

    def _reactive_cooldown_recipients(
        self,
        room_id: str,
        *,
        trigger_message_id: str,
        recipient_ids: tuple[str, ...],
        now: datetime,
    ) -> tuple[str, ...]:
        requested = set(recipient_ids)
        cooled: set[str] = set()
        events = self._event_log.events(room_id)
        task_owners = {
            grant["task"]["task_id"]: grant["hermano_id"]
            for event in events
            if event.kind == "conductor.allocation_recorded"
            for grant in event.payload["grants"]
        }
        for event in events:
            if (
                event.kind != "conductor.offer_created"
                or event.payload["offer_kind"] != OfferKind.REACTIVE.value
                or event.payload["trigger_message_id"] != trigger_message_id
                or now >= datetime.fromisoformat(event.payload["do_not_reoffer_before"])
            ):
                continue
            offer_id = event.payload["offer_id"]
            cooled.update(
                bid.payload["hermano_id"]
                for bid in events
                if bid.kind == "hermano.bid_recorded"
                and bid.payload["offer_id"] == offer_id
                and bid.payload["decision"] == BidDecision.PASS.value
            )
            cooled.update(
                task_owners[decision.payload["task_id"]]
                for decision in events
                if decision.kind == "hermano.revalidation_recorded"
                and decision.payload["decision"] == "withdraw"
                and decision.payload["task_id"] in task_owners
                and decision.payload["task_id"]
                in {
                    grant["task"]["task_id"]
                    for allocation in events
                    if allocation.kind == "conductor.allocation_recorded"
                    and allocation.payload["offer_id"] == offer_id
                    for grant in allocation.payload["grants"]
                }
            )
        return tuple(sorted(cooled & requested))


def _reason_codes(values: Iterable[str]) -> tuple[str, ...]:
    result = tuple(values)
    if not result:
        raise ValueError("at least one reason code is required")
    if any(re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", value) is None for value in result):
        raise ValueError("reason codes must be bounded uppercase identifiers")
    return result


def _milliseconds(value: timedelta) -> int:
    return round(value.total_seconds() * 1000)


def _stable_id(prefix: str, namespace: str, key: str) -> str:
    digest = hashlib.sha256(
        json.dumps([namespace, key], separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return f"{prefix}_{digest}"


def _context_dict(context: ContextReference) -> dict[str, Any]:
    return {
        "room_id": context.room_id,
        "seq": context.seq,
        "hash": context.content_hash,
    }


def _context_from_dict(data: Mapping[str, Any]) -> ContextReference:
    return ContextReference(
        room_id=data["room_id"],
        seq=data["seq"],
        content_hash=data["hash"],
    )


def _require_retry_match(
    event: RoomEvent,
    expected_kind: str,
    expected_aggregate_id: str,
    expected_fields: Mapping[str, Any],
) -> None:
    payload = event.as_dict()["payload"]
    if (
        event.kind != expected_kind
        or event.aggregate_id != expected_aggregate_id
        or any(payload.get(key) != value for key, value in expected_fields.items())
    ):
        raise IdempotencyConflict(
            f"idempotency key {event.idempotency_key!r} does not match the prior command"
        )


def _offer_from_event(event: RoomEvent) -> Offer:
    payload = event.payload
    return Offer(
        offer_id=payload["offer_id"],
        room_id=event.room_id,
        kind=OfferKind(payload["offer_kind"]),
        event_id=payload["event_id"],
        trigger_message_id=payload.get("trigger_message_id"),
        thread_id=payload.get("thread_id"),
        inspiration_context_ref=_context_from_dict(payload["inspiration_context_ref"]),
        recipient_ids=tuple(payload["recipient_ids"]),
        room_gate_reason_codes=tuple(payload["room_gate_reason_codes"]),
        created_at=datetime.fromisoformat(payload["created_at"]),
        bid_deadline=datetime.fromisoformat(payload["bid_deadline"]),
        do_not_reoffer_before=datetime.fromisoformat(payload["do_not_reoffer_before"]),
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )


def _bid_from_event(event: RoomEvent) -> Bid:
    payload = event.payload
    return Bid(
        bid_id=payload["bid_id"],
        room_id=event.room_id,
        offer_id=payload["offer_id"],
        hermano_id=payload["hermano_id"],
        decision=BidDecision(payload["decision"]),
        action_class=(
            None if payload["action_class"] is None else BidActionClass(payload["action_class"])
        ),
        strength=payload["strength"],
        reason_codes=tuple(payload["reason_codes"]),
        coarse_intent=payload["coarse_intent"],
        redundancy_key=payload["redundancy_key"],
        inspiration_context_ref=_context_from_dict(payload["inspiration_context_ref"]),
        created_at=datetime.fromisoformat(payload["created_at"]),
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )


def _allocation_from_event(event: RoomEvent) -> Allocation:
    payload = event.payload
    grants = tuple(
        SoftGrant(
            grant_id=grant["grant_id"],
            bid_id=grant["bid_id"],
            event_id=grant["event_id"],
            hermano_id=grant["hermano_id"],
            granted_at=datetime.fromisoformat(grant["granted_at"]),
            grant_expires_at=datetime.fromisoformat(grant["grant_expires_at"]),
            allocation_reason_codes=tuple(grant["allocation_reason_codes"]),
            task=AuthoringTask(
                task_id=grant["task"]["task_id"],
                sampled_delay_ms=grant["task"]["sampled_delay_ms"],
                delay_policy_version=grant["task"]["delay_policy_version"],
                scheduled_for=datetime.fromisoformat(grant["task"]["scheduled_for"]),
                idempotency_key=grant["task"]["idempotency_key"],
            ),
        )
        for grant in payload["grants"]
    )
    return Allocation(
        allocation_id=payload["allocation_id"],
        room_id=event.room_id,
        offer_id=payload["offer_id"],
        allocation_context_ref=_context_from_dict(payload["allocation_context_ref"]),
        grants=grants,
        not_granted_bid_ids=tuple(payload["not_granted_bid_ids"]),
        timed_out_hermano_ids=tuple(payload["timed_out_hermano_ids"]),
        created_at=datetime.fromisoformat(payload["created_at"]),
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )
