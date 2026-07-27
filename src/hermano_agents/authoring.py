"""Durable task claims, Hermano revalidation, and frozen generation contexts."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from typing import Any

from hermano_agents.clock import Clock
from hermano_agents.coordination import (
    BidDecision,
    ContextReference,
    CoordinationService,
    DelaySampler,
    Offer,
    OfferKind,
)
from hermano_agents.event_log import (
    IdempotencyConflict,
    RoomEvent,
    RoomSnapshot,
    SQLiteRoomEventLog,
)
from hermano_agents.policy import PolicyRegistry
from hermano_agents.scout_events import ScoutEventTransitionService


class InvalidAuthoringTransition(RuntimeError):
    """A scheduler, revalidation, or inference transition is not currently legal."""


class RevalidationAction(str, Enum):
    START_THREAD = "start_thread"
    BRIDGE = "bridge"
    REPLY = "reply"
    REACT = "react"
    PASS = "pass"
    WITHDRAW = "withdraw"
    DEFER = "defer"


_TEXT_ACTIONS = {
    RevalidationAction.START_THREAD,
    RevalidationAction.BRIDGE,
    RevalidationAction.REPLY,
}


@dataclass(frozen=True)
class TaskClaim:
    task_id: str
    grant_id: str
    worker_id: str
    attempt: int
    claimed_at: datetime
    lease_expires_at: datetime
    policy_version: str
    consent_version: str


@dataclass(frozen=True)
class PreparedGeneration:
    generation_id: str
    model_version: str
    prompt_template_version: str
    context_cutoff_seq: int
    context_hash: str
    prompt_hash: str


@dataclass(frozen=True)
class Revalidation:
    revalidation_id: str
    task_id: str
    worker_id: str
    decision: RevalidationAction
    reason_codes: tuple[str, ...]
    authorship_context_ref: ContextReference
    target_thread_id: str | None
    target_message_id: str | None
    reaction: str | None
    created_at: datetime
    prepared_generation: PreparedGeneration | None
    policy_version: str
    consent_version: str


@dataclass(frozen=True)
class InFlightGeneration:
    generation_id: str
    task_id: str
    revalidation_id: str
    hermano_id: str
    model_version: str
    prompt_template_version: str
    context_cutoff_seq: int
    context_hash: str
    prompt_hash: str
    started_at: datetime
    policy_version: str
    consent_version: str


class AuthoringService:
    """Coordinates durable due-task ownership without taking semantic authority."""

    def __init__(
        self,
        event_log: SQLiteRoomEventLog,
        clock: Clock,
        *,
        policy_version: str,
        consent_version: str,
        delay_sampler: DelaySampler,
        maximum_grants_per_offer: int = 2,
        policy_registry: PolicyRegistry,
    ) -> None:
        if not policy_version.strip() or not consent_version.strip():
            raise ValueError("policy_version and consent_version must not be blank")
        self._event_log = event_log
        self._clock = clock
        self._policy_version = policy_version
        self._consent_version = consent_version
        self._policy_registry = policy_registry
        self._coordination = CoordinationService(
            event_log,
            clock,
            policy_version=policy_version,
            consent_version=consent_version,
            delay_sampler=delay_sampler,
            maximum_grants_per_offer=maximum_grants_per_offer,
            policy_registry=policy_registry,
        )
        self._scout_events = ScoutEventTransitionService(
            event_log,
            clock,
            policy_version=policy_version,
            consent_version=consent_version,
            policy_registry=policy_registry,
        )

    def claim_due_task(
        self,
        room_id: str,
        task_id: str,
        *,
        worker_id: str,
        lease_duration: timedelta,
        idempotency_key: str,
    ) -> TaskClaim:
        if not worker_id.strip():
            raise ValueError("worker_id must not be blank")
        if lease_duration <= timedelta(0):
            raise ValueError("lease_duration must be positive")
        command = {
            "task_id": task_id,
            "worker_id": worker_id,
            "lease_duration_ms": _milliseconds(lease_duration),
        }
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            _require_retry_match(prior, "scheduler.task_claimed", task_id, command)
            return _claim_from_event(prior)

        offer, allocation, grant = self._coordination.grant_for_task(room_id, task_id)
        self._require_versions(allocation.policy_version, allocation.consent_version)
        self._require_consent(room_id, grant.hermano_id)
        now = self._clock.now()
        if now < grant.task.scheduled_for:
            raise InvalidAuthoringTransition("authoring task is not due")
        if now >= grant.grant_expires_at:
            raise InvalidAuthoringTransition("grant expired before task claim")
        task_events = self._task_events(room_id, task_id)
        revalidations = tuple(
            _revalidation_from_event(event)
            for event in task_events
            if event.kind == "hermano.revalidation_recorded"
        )
        if revalidations and revalidations[-1].prepared_generation is None:
            raise InvalidAuthoringTransition("authoring task is already terminal")
        if any(event.kind == "generation.started" for event in task_events):
            raise InvalidAuthoringTransition("authoring task has already started generation")
        claims = tuple(
            _claim_from_event(event)
            for event in task_events
            if event.kind == "scheduler.task_claimed"
        )
        if claims and now < claims[-1].lease_expires_at:
            raise InvalidAuthoringTransition("authoring task already has an active lease")
        attempt = 1 if not claims else claims[-1].attempt + 1
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="scheduler.task_claimed",
            aggregate_id=task_id,
            occurred_at=now,
            payload={
                **command,
                "grant_id": grant.grant_id,
                "offer_id": offer.offer_id,
                "attempt": attempt,
                "claimed_at": now.isoformat(),
                "lease_expires_at": (now + lease_duration).isoformat(),
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _claim_from_event(event)

    def revalidate(
        self,
        room_id: str,
        task_id: str,
        *,
        worker_id: str,
        decision: RevalidationAction,
        reason_codes: Iterable[str],
        idempotency_key: str,
        target_thread_id: str | None = None,
        target_message_id: str | None = None,
        reaction: str | None = None,
        model_version: str | None = None,
        prompt_template_version: str | None = None,
    ) -> Revalidation:
        reasons = _reason_codes(reason_codes)
        self._validate_revalidation_fields(
            decision=decision,
            target_thread_id=target_thread_id,
            target_message_id=target_message_id,
            reaction=reaction,
            model_version=model_version,
            prompt_template_version=prompt_template_version,
        )
        command = {
            "task_id": task_id,
            "worker_id": worker_id,
            "decision": decision.value,
            "reason_codes": list(reasons),
            "target_thread_id": target_thread_id,
            "target_message_id": target_message_id,
            "reaction": reaction,
            "model_version": model_version,
            "prompt_template_version": prompt_template_version,
        }
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            _require_retry_match(prior, "hermano.revalidation_recorded", task_id, command)
            return _revalidation_from_event(prior)

        offer, allocation, grant = self._coordination.grant_for_task(room_id, task_id)
        self._require_versions(allocation.policy_version, allocation.consent_version)
        self._require_consent(room_id, grant.hermano_id)
        self._require_offer_sources(room_id, offer)
        if offer.kind == OfferKind.NEW_THREAD and decision in {
            RevalidationAction.REPLY,
            RevalidationAction.REACT,
        }:
            raise InvalidAuthoringTransition(
                "new-thread offers cannot revalidate as replies or reactions"
            )
        bid = next(
            bid
            for bid in self._coordination.bids_for_offer(room_id, offer.offer_id)
            if bid.bid_id == grant.bid_id
        )
        if bid.decision != BidDecision.BID:
            raise InvalidAuthoringTransition("grant does not reference an actual bid")
        now = self._clock.now()
        claim = self._latest_claim(room_id, task_id)
        if claim is None or claim.worker_id != worker_id:
            raise InvalidAuthoringTransition("revalidation requires the worker's active lease")
        if now >= claim.lease_expires_at:
            raise InvalidAuthoringTransition("task lease expired before revalidation")
        if now >= grant.grant_expires_at:
            raise InvalidAuthoringTransition("grant expired before revalidation")
        if any(
            event.kind == "hermano.revalidation_recorded"
            for event in self._task_events(room_id, task_id)
        ):
            raise InvalidAuthoringTransition("authoring task has already been revalidated")

        snapshot = self._event_log.snapshot(room_id)
        if snapshot.seq < offer.inspiration_context_ref.seq:
            raise InvalidAuthoringTransition(
                "authorship context cannot precede inspiration context"
            )
        context = ContextReference(room_id, snapshot.seq, snapshot.content_hash)
        prepared: dict[str, Any] | None = None
        if decision in _TEXT_ACTIONS:
            assert model_version is not None
            assert prompt_template_version is not None
            generation_id = _stable_id("generation", room_id, idempotency_key)
            prompt_hash = _prompt_hash(
                context=context,
                topic_reference=offer.event_id or offer.trigger_message_id or offer.offer_id,
                coarse_intent=bid.coarse_intent,
                decision=decision,
                model_version=model_version,
                prompt_template_version=prompt_template_version,
            )
            prepared = {
                "generation_id": generation_id,
                "model_version": model_version,
                "prompt_template_version": prompt_template_version,
                "context_cutoff_seq": context.seq,
                "context_hash": context.content_hash,
                "prompt_hash": prompt_hash,
            }
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="hermano.revalidation_recorded",
            aggregate_id=task_id,
            occurred_at=now,
            payload={
                **command,
                "revalidation_id": _stable_id("revalidation", room_id, idempotency_key),
                "authorship_context_ref": _context_dict(context),
                "prepared_generation": prepared,
                "created_at": now.isoformat(),
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _revalidation_from_event(event)

    def begin_generation(
        self,
        room_id: str,
        task_id: str,
        *,
        worker_id: str,
        idempotency_key: str,
    ) -> InFlightGeneration:
        command = {"task_id": task_id, "worker_id": worker_id}
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            _require_retry_match(prior, "generation.started", task_id, command)
            return _generation_from_event(prior)

        _, allocation, grant = self._coordination.grant_for_task(room_id, task_id)
        self._require_versions(allocation.policy_version, allocation.consent_version)
        self._require_consent(room_id, grant.hermano_id)
        revalidation = self._latest_revalidation(room_id, task_id)
        if revalidation is None or revalidation.prepared_generation is None:
            raise InvalidAuthoringTransition(
                "text generation requires successful text revalidation"
            )
        if any(event.kind == "generation.started" for event in self._task_events(room_id, task_id)):
            raise InvalidAuthoringTransition("generation has already started")
        now = self._clock.now()
        claim = self._latest_claim(room_id, task_id)
        if claim is None or claim.worker_id != worker_id or now >= claim.lease_expires_at:
            raise InvalidAuthoringTransition("generation requires the worker's active lease")
        if now >= grant.grant_expires_at:
            raise InvalidAuthoringTransition("grant expired before generation start")
        if now < grant.task.scheduled_for:
            raise InvalidAuthoringTransition("generation cannot start before the task is due")
        prepared = revalidation.prepared_generation
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="generation.started",
            aggregate_id=task_id,
            occurred_at=now,
            payload={
                **command,
                "generation_id": prepared.generation_id,
                "revalidation_id": revalidation.revalidation_id,
                "hermano_id": grant.hermano_id,
                "model_version": prepared.model_version,
                "prompt_template_version": prepared.prompt_template_version,
                "context_cutoff_seq": prepared.context_cutoff_seq,
                "context_hash": prepared.context_hash,
                "prompt_hash": prepared.prompt_hash,
                "started_at": now.isoformat(),
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _generation_from_event(event)

    def generation_context(self, room_id: str, generation_id: str) -> RoomSnapshot:
        generation = self.get_generation(room_id, generation_id)
        snapshot = self._event_log.snapshot(room_id, through_seq=generation.context_cutoff_seq)
        if snapshot.content_hash != generation.context_hash:
            raise InvalidAuthoringTransition("frozen generation context hash mismatch")
        return snapshot

    def get_generation(self, room_id: str, generation_id: str) -> InFlightGeneration:
        return self._find_generation(room_id, generation_id)

    def get_revalidation(self, room_id: str, task_id: str) -> Revalidation:
        revalidation = self._latest_revalidation(room_id, task_id)
        if revalidation is None:
            raise KeyError(f"task {task_id!r} has no revalidation in room {room_id!r}")
        return revalidation

    def _task_events(self, room_id: str, task_id: str) -> tuple[RoomEvent, ...]:
        return self._event_log.events(room_id, aggregate_id=task_id)

    def _latest_claim(self, room_id: str, task_id: str) -> TaskClaim | None:
        claims = [
            _claim_from_event(event)
            for event in self._task_events(room_id, task_id)
            if event.kind == "scheduler.task_claimed"
        ]
        return None if not claims else claims[-1]

    def _latest_revalidation(self, room_id: str, task_id: str) -> Revalidation | None:
        decisions = [
            _revalidation_from_event(event)
            for event in self._task_events(room_id, task_id)
            if event.kind == "hermano.revalidation_recorded"
        ]
        return None if not decisions else decisions[-1]

    def _find_generation(self, room_id: str, generation_id: str) -> InFlightGeneration:
        for event in self._event_log.events(room_id):
            if (
                event.kind == "generation.started"
                and event.payload["generation_id"] == generation_id
            ):
                return _generation_from_event(event)
        raise KeyError(f"unknown generation {generation_id!r} in room {room_id!r}")

    def _require_versions(self, policy_version: str, consent_version: str) -> None:
        if policy_version != self._policy_version or consent_version != self._consent_version:
            raise InvalidAuthoringTransition(
                "authoring policy and consent versions must match the grant"
            )

    def _require_consent(self, room_id: str, hermano_id: str) -> None:
        self._policy_registry.require_consent(
            room_id,
            hermano_id,
            self._consent_version,
            purpose="simulation",
        )

    def _require_offer_sources(self, room_id: str, offer: Offer) -> None:
        if offer.event_id is None:
            return
        scout_event = self._scout_events.get(room_id, offer.event_id)
        for source in scout_event.observation.source_refs:
            self._policy_registry.require_source(
                room_id,
                source.authorization_id,
                self._policy_version,
                purpose="scout_ingestion",
                sensitivity=scout_event.observation.sensitivity,
            )

    @staticmethod
    def _validate_revalidation_fields(
        *,
        decision: RevalidationAction,
        target_thread_id: str | None,
        target_message_id: str | None,
        reaction: str | None,
        model_version: str | None,
        prompt_template_version: str | None,
    ) -> None:
        if decision in _TEXT_ACTIONS:
            if not model_version or not prompt_template_version:
                raise ValueError("text actions require model and prompt-template versions")
            if reaction is not None:
                raise ValueError("text actions cannot include a reaction")
        elif model_version is not None or prompt_template_version is not None:
            raise ValueError("non-text actions cannot prepare a text generation")
        if decision == RevalidationAction.BRIDGE and not target_thread_id:
            raise ValueError("bridge requires target_thread_id")
        if decision == RevalidationAction.REACT:
            if not target_message_id or not reaction:
                raise ValueError("react requires target_message_id and reaction")
        elif reaction is not None:
            raise ValueError("only react may include a reaction")
        if decision in {
            RevalidationAction.PASS,
            RevalidationAction.WITHDRAW,
            RevalidationAction.DEFER,
        } and (target_thread_id is not None or target_message_id is not None):
            raise ValueError("pass, withdraw, and defer cannot include a target")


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


def _prompt_hash(
    *,
    context: ContextReference,
    topic_reference: str,
    coarse_intent: str | None,
    decision: RevalidationAction,
    model_version: str,
    prompt_template_version: str,
) -> str:
    serialized = json.dumps(
        {
            "context_hash": context.content_hash,
            "context_cutoff_seq": context.seq,
            "topic_reference": topic_reference,
            "coarse_intent": coarse_intent,
            "decision": decision.value,
            "model_version": model_version,
            "prompt_template_version": prompt_template_version,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return f"sha256:{hashlib.sha256(serialized).hexdigest()}"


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


def _claim_from_event(event: RoomEvent) -> TaskClaim:
    payload = event.payload
    return TaskClaim(
        task_id=payload["task_id"],
        grant_id=payload["grant_id"],
        worker_id=payload["worker_id"],
        attempt=payload["attempt"],
        claimed_at=datetime.fromisoformat(payload["claimed_at"]),
        lease_expires_at=datetime.fromisoformat(payload["lease_expires_at"]),
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )


def _prepared_generation_from_dict(
    data: Mapping[str, Any] | None,
) -> PreparedGeneration | None:
    if data is None:
        return None
    return PreparedGeneration(
        generation_id=data["generation_id"],
        model_version=data["model_version"],
        prompt_template_version=data["prompt_template_version"],
        context_cutoff_seq=data["context_cutoff_seq"],
        context_hash=data["context_hash"],
        prompt_hash=data["prompt_hash"],
    )


def _revalidation_from_event(event: RoomEvent) -> Revalidation:
    payload = event.payload
    return Revalidation(
        revalidation_id=payload["revalidation_id"],
        task_id=payload["task_id"],
        worker_id=payload["worker_id"],
        decision=RevalidationAction(payload["decision"]),
        reason_codes=tuple(payload["reason_codes"]),
        authorship_context_ref=_context_from_dict(payload["authorship_context_ref"]),
        target_thread_id=payload["target_thread_id"],
        target_message_id=payload["target_message_id"],
        reaction=payload["reaction"],
        created_at=datetime.fromisoformat(payload["created_at"]),
        prepared_generation=_prepared_generation_from_dict(payload["prepared_generation"]),
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )


def _generation_from_event(event: RoomEvent) -> InFlightGeneration:
    payload = event.payload
    return InFlightGeneration(
        generation_id=payload["generation_id"],
        task_id=payload["task_id"],
        revalidation_id=payload["revalidation_id"],
        hermano_id=payload["hermano_id"],
        model_version=payload["model_version"],
        prompt_template_version=payload["prompt_template_version"],
        context_cutoff_seq=payload["context_cutoff_seq"],
        context_hash=payload["context_hash"],
        prompt_hash=payload["prompt_hash"],
        started_at=datetime.fromisoformat(payload["started_at"]),
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )
