"""Validated Scout observations and their replayable lifecycle."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any

from hermano_agents.clock import Clock, require_utc
from hermano_agents.event_log import IdempotencyConflict, RoomEvent, SQLiteRoomEventLog
from hermano_agents.policy import PolicyRegistry


class InvalidScoutTransition(RuntimeError):
    """A requested Scout-event lifecycle transition is illegal or premature."""


class ScoutEventState(str, Enum):
    OBSERVED = "observed"
    NORMALIZED = "normalized"
    QUEUED = "queued"
    DEFERRED = "deferred"
    OFFERED = "offered"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Claim:
    claim: str
    provenance_id: str

    def __post_init__(self) -> None:
        if not self.claim.strip() or not self.provenance_id.strip():
            raise ValueError("claim and provenance_id must not be blank")


@dataclass(frozen=True)
class SourceReference:
    provenance_id: str
    authorization_id: str

    def __post_init__(self) -> None:
        if not self.provenance_id.strip() or not self.authorization_id.strip():
            raise ValueError("provenance_id and authorization_id must not be blank")


@dataclass(frozen=True)
class ScoutObservation:
    """Facts the Scout may record without choosing a speaker or writing dialogue."""

    kind: str
    title: str
    summary: str
    facts: tuple[Claim, ...]
    observed_at: datetime
    source_published_at: datetime | None
    ingested_at: datetime
    expires_at: datetime
    dedupe_key: str
    sensitivity: str
    source_refs: tuple[SourceReference, ...]
    revision: int = 1

    def __post_init__(self) -> None:
        for field_name in ("kind", "title", "summary", "dedupe_key", "sensitivity"):
            if not getattr(self, field_name).strip():
                raise ValueError(f"{field_name} must not be blank")
        require_utc(self.observed_at, "observed_at")
        require_utc(self.ingested_at, "ingested_at")
        require_utc(self.expires_at, "expires_at")
        if self.source_published_at is not None:
            require_utc(self.source_published_at, "source_published_at")
        if self.expires_at <= self.observed_at:
            raise ValueError("expires_at must be later than observed_at")
        if self.revision < 1:
            raise ValueError("revision must be positive")
        authorized_provenance = {source.provenance_id for source in self.source_refs}
        missing = {fact.provenance_id for fact in self.facts} - authorized_provenance
        if missing:
            raise ValueError(f"facts reference unauthorized provenance: {sorted(missing)}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "facts": [
                {"claim": fact.claim, "provenance_id": fact.provenance_id} for fact in self.facts
            ],
            "observed_at": self.observed_at.isoformat(),
            "source_published_at": (
                None if self.source_published_at is None else self.source_published_at.isoformat()
            ),
            "ingested_at": self.ingested_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "dedupe_key": self.dedupe_key,
            "sensitivity": self.sensitivity,
            "source_refs": [
                {
                    "provenance_id": source.provenance_id,
                    "authorization_id": source.authorization_id,
                }
                for source in self.source_refs
            ],
            "revision": self.revision,
        }


@dataclass(frozen=True)
class ScoutEventProjection:
    event_id: str
    room_id: str
    state: ScoutEventState
    observation: ScoutObservation
    latest_seq: int
    policy_version: str
    consent_version: str
    attempt_count: int = 0
    retry_not_before: datetime | None = None


_ALLOWED_TRANSITIONS = {
    ScoutEventState.OBSERVED: {ScoutEventState.NORMALIZED},
    ScoutEventState.NORMALIZED: {ScoutEventState.QUEUED},
    ScoutEventState.QUEUED: {
        ScoutEventState.DEFERRED,
        ScoutEventState.OFFERED,
        ScoutEventState.EXPIRED,
    },
    ScoutEventState.DEFERRED: {ScoutEventState.QUEUED, ScoutEventState.EXPIRED},
    ScoutEventState.OFFERED: {ScoutEventState.EXPIRED},
    ScoutEventState.EXPIRED: set(),
}


class ScoutEventTransitionService:
    """Command side for the deterministic Scout-event lifecycle."""

    def __init__(
        self,
        event_log: SQLiteRoomEventLog,
        clock: Clock,
        *,
        policy_version: str,
        consent_version: str,
        policy_registry: PolicyRegistry,
    ) -> None:
        if not policy_version.strip() or not consent_version.strip():
            raise ValueError("policy_version and consent_version must not be blank")
        self._event_log = event_log
        self._clock = clock
        self._policy_version = policy_version
        self._consent_version = consent_version
        self._policy_registry = policy_registry

    def observe(
        self, room_id: str, observation: ScoutObservation, *, idempotency_key: str
    ) -> ScoutEventProjection:
        event_id = _stable_id("scout", room_id, idempotency_key)
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is not None:
            if (
                prior.aggregate_id != event_id
                or prior.kind != "scout_event.observed"
                or prior.as_dict()["payload"]["observation"] != observation.as_dict()
            ):
                raise IdempotencyConflict(
                    f"idempotency key {idempotency_key!r} does not match the prior observation"
                )
            return self.get(room_id, event_id)

        for source in observation.source_refs:
            self._policy_registry.require_source(
                room_id,
                source.authorization_id,
                self._policy_version,
                purpose="scout_ingestion",
                sensitivity=observation.sensitivity,
            )
        self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind="scout_event.observed",
            aggregate_id=event_id,
            occurred_at=self._clock.now(),
            payload={
                "from_state": None,
                "to_state": ScoutEventState.OBSERVED.value,
                "observation": observation.as_dict(),
                "reason_codes": ["SOURCE_AUTHORIZED"],
            },
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return self.get(room_id, event_id)

    def normalize(
        self, room_id: str, event_id: str, *, idempotency_key: str
    ) -> ScoutEventProjection:
        return self._transition(
            room_id,
            event_id,
            ScoutEventState.NORMALIZED,
            idempotency_key=idempotency_key,
            reason_codes=("SCHEMA_VALID", "PROVENANCE_ATTACHED"),
        )

    def queue(self, room_id: str, event_id: str, *, idempotency_key: str) -> ScoutEventProjection:
        reason_codes = ("READY_FOR_ROOM_GATE",)
        retried = self._idempotent_retry(
            room_id,
            event_id,
            ScoutEventState.QUEUED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
        )
        if retried is not None:
            return retried
        projection = self.get(room_id, event_id)
        now = self._clock.now()
        if projection.state == ScoutEventState.DEFERRED:
            if projection.retry_not_before is not None and now < projection.retry_not_before:
                raise InvalidScoutTransition("deferred event is not eligible for requeue yet")
            if now >= projection.observation.expires_at:
                raise InvalidScoutTransition("expired event cannot be requeued")
        return self._transition(
            room_id,
            event_id,
            ScoutEventState.QUEUED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
        )

    def defer(
        self,
        room_id: str,
        event_id: str,
        *,
        retry_not_before: datetime,
        reason_codes: Iterable[str],
        idempotency_key: str,
    ) -> ScoutEventProjection:
        require_utc(retry_not_before, "retry_not_before")
        reason_codes = tuple(reason_codes)
        extra_payload = {"retry_not_before": retry_not_before.isoformat()}
        retried = self._idempotent_retry(
            room_id,
            event_id,
            ScoutEventState.DEFERRED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
            extra_payload=extra_payload,
        )
        if retried is not None:
            return retried
        projection = self.get(room_id, event_id)
        now = self._clock.now()
        if retry_not_before <= now:
            raise InvalidScoutTransition("retry_not_before must be in the future")
        if retry_not_before >= projection.observation.expires_at:
            raise InvalidScoutTransition("deferral must leave time before hard expiry")
        return self._transition(
            room_id,
            event_id,
            ScoutEventState.DEFERRED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
            extra_payload=extra_payload,
        )

    def offer(
        self,
        room_id: str,
        event_id: str,
        *,
        reason_codes: Iterable[str],
        idempotency_key: str,
    ) -> ScoutEventProjection:
        reason_codes = tuple(reason_codes)
        retried = self._idempotent_retry(
            room_id,
            event_id,
            ScoutEventState.OFFERED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
        )
        if retried is not None:
            return retried
        projection = self.get(room_id, event_id)
        if self._clock.now() >= projection.observation.expires_at:
            raise InvalidScoutTransition("expired event cannot be offered")
        return self._transition(
            room_id,
            event_id,
            ScoutEventState.OFFERED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
        )

    def expire(self, room_id: str, event_id: str, *, idempotency_key: str) -> ScoutEventProjection:
        reason_codes = ("HARD_EXPIRY_REACHED",)
        retried = self._idempotent_retry(
            room_id,
            event_id,
            ScoutEventState.EXPIRED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
        )
        if retried is not None:
            return retried
        projection = self.get(room_id, event_id)
        if self._clock.now() < projection.observation.expires_at:
            raise InvalidScoutTransition("event cannot expire before its hard expiry")
        return self._transition(
            room_id,
            event_id,
            ScoutEventState.EXPIRED,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
        )

    def get(self, room_id: str, event_id: str) -> ScoutEventProjection:
        events = self._event_log.events(room_id, aggregate_id=event_id)
        if not events:
            raise KeyError(f"unknown Scout event {event_id!r} in room {room_id!r}")
        return replay_scout_event(events)

    def _transition(
        self,
        room_id: str,
        event_id: str,
        target: ScoutEventState,
        *,
        idempotency_key: str,
        reason_codes: tuple[str, ...],
        extra_payload: dict[str, Any] | None = None,
    ) -> ScoutEventProjection:
        if not reason_codes or any(not reason.strip() for reason in reason_codes):
            raise ValueError("at least one non-blank reason code is required")

        retried = self._idempotent_retry(
            room_id,
            event_id,
            target,
            idempotency_key=idempotency_key,
            reason_codes=reason_codes,
            extra_payload=extra_payload,
        )
        if retried is not None:
            return retried

        projection = self.get(room_id, event_id)
        if (
            projection.policy_version != self._policy_version
            or projection.consent_version != self._consent_version
        ):
            raise InvalidScoutTransition(
                "transition policy and consent versions must match the aggregate"
            )
        if target not in _ALLOWED_TRANSITIONS[projection.state]:
            raise InvalidScoutTransition(
                f"cannot transition Scout event from {projection.state.value} to {target.value}"
            )
        payload: dict[str, Any] = {
            "from_state": projection.state.value,
            "to_state": target.value,
            "reason_codes": list(reason_codes),
        }
        if extra_payload:
            payload.update(extra_payload)
        self._event_log.append(
            event_id=_stable_id("log", room_id, idempotency_key),
            room_id=room_id,
            kind=f"scout_event.{target.value}",
            aggregate_id=event_id,
            occurred_at=self._clock.now(),
            payload=payload,
            policy_version=self._policy_version,
            consent_version=self._consent_version,
            idempotency_key=idempotency_key,
        )
        return self.get(room_id, event_id)

    def _idempotent_retry(
        self,
        room_id: str,
        event_id: str,
        target: ScoutEventState,
        *,
        idempotency_key: str,
        reason_codes: tuple[str, ...],
        extra_payload: dict[str, Any] | None = None,
    ) -> ScoutEventProjection | None:
        prior = self._event_log.get_by_idempotency_key(room_id, idempotency_key)
        if prior is None:
            return None
        expected = {
            "to_state": target.value,
            "reason_codes": list(reason_codes),
            **(extra_payload or {}),
        }
        payload = prior.as_dict()["payload"]
        if prior.aggregate_id != event_id or any(
            payload.get(key) != value for key, value in expected.items()
        ):
            raise IdempotencyConflict(
                f"idempotency key {idempotency_key!r} does not match the prior transition"
            )
        return self.get(room_id, event_id)


def replay_scout_event(events: Iterable[RoomEvent]) -> ScoutEventProjection:
    """Rebuild and validate one Scout-event aggregate from its transition stream."""
    ordered = tuple(events)
    if not ordered:
        raise ValueError("cannot replay an empty Scout-event stream")
    first = ordered[0]
    if first.kind != "scout_event.observed":
        raise InvalidScoutTransition("Scout-event stream must begin with observed")
    observation = _observation_from_dict(first.payload["observation"])
    if first.payload["from_state"] is not None:
        raise InvalidScoutTransition("observed transition must not have a prior state")
    if first.payload["to_state"] != ScoutEventState.OBSERVED.value:
        raise InvalidScoutTransition("Scout-event stream must begin in observed state")
    state = ScoutEventState.OBSERVED
    retry_not_before: datetime | None = None
    attempts = 0
    previous_seq = first.seq

    for event in ordered[1:]:
        if event.room_id != first.room_id or event.aggregate_id != first.aggregate_id:
            raise InvalidScoutTransition("mixed aggregate stream")
        if event.seq <= previous_seq:
            raise InvalidScoutTransition("Scout-event sequence must be strictly increasing")
        if (
            event.policy_version != first.policy_version
            or event.consent_version != first.consent_version
        ):
            raise InvalidScoutTransition("Scout-event stream crossed a policy or consent version")
        from_state = ScoutEventState(event.payload["from_state"])
        to_state = ScoutEventState(event.payload["to_state"])
        if from_state != state or to_state not in _ALLOWED_TRANSITIONS[state]:
            raise InvalidScoutTransition(
                f"illegal replay transition {from_state.value} -> {to_state.value}"
            )
        state = to_state
        if state == ScoutEventState.DEFERRED:
            attempts += 1
            retry_not_before = datetime.fromisoformat(event.payload["retry_not_before"])
        elif state == ScoutEventState.QUEUED:
            retry_not_before = None
        previous_seq = event.seq

    return ScoutEventProjection(
        event_id=first.aggregate_id,
        room_id=first.room_id,
        state=state,
        observation=observation,
        latest_seq=ordered[-1].seq,
        policy_version=first.policy_version,
        consent_version=first.consent_version,
        attempt_count=attempts,
        retry_not_before=retry_not_before,
    )


def _stable_id(prefix: str, room_id: str, idempotency_key: str) -> str:
    digest = hashlib.sha256(
        json.dumps([room_id, idempotency_key], separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return f"{prefix}_{digest}"


def _observation_from_dict(data: Any) -> ScoutObservation:
    return ScoutObservation(
        kind=data["kind"],
        title=data["title"],
        summary=data["summary"],
        facts=tuple(Claim(**fact) for fact in data["facts"]),
        observed_at=datetime.fromisoformat(data["observed_at"]),
        source_published_at=(
            None
            if data["source_published_at"] is None
            else datetime.fromisoformat(data["source_published_at"])
        ),
        ingested_at=datetime.fromisoformat(data["ingested_at"]),
        expires_at=datetime.fromisoformat(data["expires_at"]),
        dedupe_key=data["dedupe_key"],
        sensitivity=data["sensitivity"],
        source_refs=tuple(SourceReference(**source) for source in data["source_refs"]),
        revision=data["revision"],
    )
