"""Grounded generation completion and effectively-once chat emission."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from hermano_agents.authoring import AuthoringService, InFlightGeneration
from hermano_agents.clock import Clock
from hermano_agents.coordination import CoordinationService, DelaySampler
from hermano_agents.event_log import (
    IdempotencyConflict,
    RoomEvent,
    SQLiteRoomEventLog,
)
from hermano_agents.scout_events import ScoutEventTransitionService


class GroundingViolation(RuntimeError):
    """Generated output contains a claim unsupported by the active claim policy."""


class InvalidChatTransition(RuntimeError):
    """Generation completion or chat emission is not currently legal."""


class OutputClaimKind(str, Enum):
    EXTERNAL_FACT = "external_fact"
    PERSONAL_FACT = "personal_fact"
    OPINION = "opinion"
    UNCERTAINTY = "uncertainty"


@dataclass(frozen=True)
class OutputClaim:
    text: str
    kind: OutputClaimKind
    provenance_id: str | None = None

    def __post_init__(self) -> None:
        if not self.text.strip():
            raise ValueError("claim text must not be blank")
        if self.kind == OutputClaimKind.EXTERNAL_FACT and not self.provenance_id:
            raise ValueError("external facts require provenance_id")
        if self.kind in {OutputClaimKind.OPINION, OutputClaimKind.UNCERTAINTY}:
            if self.provenance_id is not None:
                raise ValueError("opinions and uncertainty cannot claim factual provenance")


@dataclass(frozen=True)
class CompletedGeneration:
    generation_id: str
    task_id: str
    hermano_id: str
    text: str
    claims: tuple[OutputClaim, ...]
    completed_at: datetime
    outbox_key: str
    policy_version: str
    consent_version: str


@dataclass(frozen=True)
class CommittedMessage:
    message_id: str
    room_id: str
    seq: int
    generation_id: str
    hermano_id: str
    text: str
    claims: tuple[OutputClaim, ...]
    emitted_at: datetime
    outbox_key: str
    policy_version: str
    consent_version: str
    thread_id: str | None = None
    reply_to_message_id: str | None = None
    related_event_id: str | None = None


class ChatService:
    """Validates grounded output and commits one message per generation."""

    def __init__(
        self,
        event_log: SQLiteRoomEventLog,
        clock: Clock,
        *,
        policy_version: str,
        consent_version: str,
        delay_sampler: DelaySampler,
        maximum_grants_per_offer: int = 2,
    ) -> None:
        if not policy_version.strip() or not consent_version.strip():
            raise ValueError("policy_version and consent_version must not be blank")
        self._event_log = event_log
        self._clock = clock
        self._policy_version = policy_version
        self._consent_version = consent_version
        self._authoring = AuthoringService(
            event_log,
            clock,
            policy_version=policy_version,
            consent_version=consent_version,
            delay_sampler=delay_sampler,
            maximum_grants_per_offer=maximum_grants_per_offer,
        )
        self._coordination = CoordinationService(
            event_log,
            clock,
            policy_version=policy_version,
            consent_version=consent_version,
            delay_sampler=delay_sampler,
            maximum_grants_per_offer=maximum_grants_per_offer,
        )
        self._scout_events = ScoutEventTransitionService(
            event_log,
            clock,
            policy_version=policy_version,
            consent_version=consent_version,
        )

    def complete_generation(
        self,
        room_id: str,
        generation_id: str,
        *,
        text: str,
        claims: Iterable[OutputClaim],
        idempotency_key: str,
    ) -> CompletedGeneration:
        claims = tuple(claims)
        if not text or text != text.strip():
            raise ValueError("generated text must be non-blank and trimmed")
        command = {
            "generation_id": generation_id,
            "text": text,
            "claims": [_claim_dict(claim) for claim in claims],
        }
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            _require_retry_match(prior, "generation.completed", generation_id, command)
            return _completion_from_event(prior)
        existing = self._find_completion(room_id, generation_id)
        if existing is not None:
            if existing.text == text and existing.claims == claims:
                return existing
            raise InvalidChatTransition("generation has already completed with different output")

        generation = self._authoring.get_generation(room_id, generation_id)
        self._require_versions(generation.policy_version, generation.consent_version)
        self._validate_grounding(room_id, generation, text, claims)
        now = self._clock.now()
        if now <= generation.started_at:
            raise InvalidChatTransition("generation must complete after inference starts")
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="generation.completed",
            aggregate_id=generation.task_id,
            occurred_at=now,
            payload={
                **command,
                "task_id": generation.task_id,
                "hermano_id": generation.hermano_id,
                "completed_at": now.isoformat(),
                "outbox_key": f"chat:{generation_id}",
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _completion_from_event(event)

    def commit_message(
        self,
        room_id: str,
        generation_id: str,
        *,
        idempotency_key: str,
    ) -> CommittedMessage:
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            _require_retry_match(
                prior,
                "chat.message_committed",
                generation_id,
                {"generation_id": generation_id},
            )
            return _message_from_event(prior)
        existing = self._find_message(room_id, generation_id)
        if existing is not None:
            return existing

        completion = self._find_completion(room_id, generation_id)
        if completion is None:
            raise InvalidChatTransition("generation must complete before message commit")
        self._require_versions(completion.policy_version, completion.consent_version)
        now = self._clock.now()
        if now <= completion.completed_at:
            raise InvalidChatTransition("message must emit after generation completion")
        message_id = _stable_id("message", room_id, generation_id)
        generation = self._authoring.get_generation(room_id, generation_id)
        offer, _, _ = self._coordination.grant_for_task(room_id, generation.task_id)
        thread_id = offer.thread_id or _stable_id("thread", room_id, message_id)
        event = self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="chat.message_committed",
            aggregate_id=generation_id,
            occurred_at=now,
            payload={
                "message_id": message_id,
                "generation_id": generation_id,
                "hermano_id": completion.hermano_id,
                "text": completion.text,
                "claims": [_claim_dict(claim) for claim in completion.claims],
                "emitted_at": now.isoformat(),
                "outbox_key": completion.outbox_key,
                "thread_id": thread_id,
                "reply_to_message_id": offer.trigger_message_id,
                "related_event_id": offer.event_id,
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return _message_from_event(event)

    def _validate_grounding(
        self,
        room_id: str,
        generation: InFlightGeneration,
        text: str,
        claims: tuple[OutputClaim, ...],
    ) -> None:
        offer, _, _ = self._coordination.grant_for_task(room_id, generation.task_id)
        if offer.event_id is not None:
            scout_event = self._scout_events.get(room_id, offer.event_id)
            allowed_provenance = {
                source.provenance_id for source in scout_event.observation.source_refs
            }
        else:
            allowed_provenance = {
                claim["provenance_id"]
                for event in self._event_log.events(room_id)
                if event.kind == "chat.message_committed"
                and event.payload["message_id"] == offer.trigger_message_id
                for claim in event.payload["claims"]
                if claim["provenance_id"] is not None
            }
        for claim in claims:
            if claim.text not in text:
                raise GroundingViolation("structured claim text is absent from generated output")
            if claim.kind == OutputClaimKind.PERSONAL_FACT:
                raise GroundingViolation(
                    "personal facts are blocked until a consented personal claim ledger exists"
                )
            if (
                claim.kind == OutputClaimKind.EXTERNAL_FACT
                and claim.provenance_id not in allowed_provenance
            ):
                raise GroundingViolation(
                    f"external claim uses unauthorized provenance {claim.provenance_id!r}"
                )

    def _find_completion(self, room_id: str, generation_id: str) -> CompletedGeneration | None:
        for event in self._event_log.events(room_id):
            if (
                event.kind == "generation.completed"
                and event.payload["generation_id"] == generation_id
            ):
                return _completion_from_event(event)
        return None

    def _find_message(self, room_id: str, generation_id: str) -> CommittedMessage | None:
        for event in self._event_log.events(room_id):
            if (
                event.kind == "chat.message_committed"
                and event.payload["generation_id"] == generation_id
            ):
                return _message_from_event(event)
        return None

    def _require_versions(self, policy_version: str, consent_version: str) -> None:
        if policy_version != self._policy_version or consent_version != self._consent_version:
            raise InvalidChatTransition(
                "chat policy and consent versions must match the generation"
            )


def _claim_dict(claim: OutputClaim) -> dict[str, Any]:
    return {
        "text": claim.text,
        "kind": claim.kind.value,
        "provenance_id": claim.provenance_id,
    }


def _claim_from_dict(data: Mapping[str, Any]) -> OutputClaim:
    return OutputClaim(
        text=data["text"],
        kind=OutputClaimKind(data["kind"]),
        provenance_id=data["provenance_id"],
    )


def _stable_id(prefix: str, namespace: str, key: str) -> str:
    digest = hashlib.sha256(
        json.dumps([namespace, key], separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return f"{prefix}_{digest}"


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


def _completion_from_event(event: RoomEvent) -> CompletedGeneration:
    payload = event.payload
    return CompletedGeneration(
        generation_id=payload["generation_id"],
        task_id=payload["task_id"],
        hermano_id=payload["hermano_id"],
        text=payload["text"],
        claims=tuple(_claim_from_dict(claim) for claim in payload["claims"]),
        completed_at=datetime.fromisoformat(payload["completed_at"]),
        outbox_key=payload["outbox_key"],
        policy_version=event.policy_version,
        consent_version=event.consent_version,
    )


def _message_from_event(event: RoomEvent) -> CommittedMessage:
    payload = event.payload
    return CommittedMessage(
        message_id=payload["message_id"],
        room_id=event.room_id,
        seq=event.seq,
        generation_id=payload["generation_id"],
        hermano_id=payload["hermano_id"],
        text=payload["text"],
        claims=tuple(_claim_from_dict(claim) for claim in payload["claims"]),
        emitted_at=datetime.fromisoformat(payload["emitted_at"]),
        outbox_key=payload["outbox_key"],
        policy_version=event.policy_version,
        consent_version=event.consent_version,
        thread_id=payload.get("thread_id"),
        reply_to_message_id=payload.get("reply_to_message_id"),
        related_event_id=payload.get("related_event_id"),
    )
