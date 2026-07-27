"""Deterministic room-state projection and configurable Conductor gates."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from hermano_agents.clock import Clock
from hermano_agents.event_log import SQLiteRoomEventLog


@dataclass(frozen=True)
class RoomFeatures:
    room_id: str
    through_seq: int
    observed_at: datetime
    recent_message_count: int
    recent_reaction_count: int
    pending_offer_count: int
    active_task_count: int
    in_flight_generation_count: int
    last_activity_at: datetime | None

    @property
    def recent_activity_count(self) -> int:
        return self.recent_message_count + self.recent_reaction_count

    def as_dict(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "through_seq": self.through_seq,
            "observed_at": self.observed_at.isoformat(),
            "recent_message_count": self.recent_message_count,
            "recent_reaction_count": self.recent_reaction_count,
            "recent_activity_count": self.recent_activity_count,
            "pending_offer_count": self.pending_offer_count,
            "active_task_count": self.active_task_count,
            "in_flight_generation_count": self.in_flight_generation_count,
            "last_activity_at": (
                None if self.last_activity_at is None else self.last_activity_at.isoformat()
            ),
        }


@dataclass(frozen=True)
class RoomGateConfig:
    recent_window: timedelta = timedelta(hours=1)
    maximum_recent_activity: int = 120
    maximum_pending_offers: int = 4
    maximum_active_tasks: int = 4
    minimum_new_thread_silence: timedelta = timedelta(0)

    def __post_init__(self) -> None:
        if self.recent_window <= timedelta(0):
            raise ValueError("recent_window must be positive")
        if (
            min(
                self.maximum_recent_activity,
                self.maximum_pending_offers,
                self.maximum_active_tasks,
            )
            < 0
        ):
            raise ValueError("room gate limits cannot be negative")
        if self.minimum_new_thread_silence < timedelta(0):
            raise ValueError("minimum_new_thread_silence cannot be negative")


@dataclass(frozen=True)
class RoomGateAssessment:
    stage: str
    allowed: bool
    reason_codes: tuple[str, ...]
    features: RoomFeatures
    activity_since_context: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "allowed": self.allowed,
            "reason_codes": list(self.reason_codes),
            "activity_since_context": self.activity_since_context,
            "features": self.features.as_dict(),
        }


class RoomFeatureService:
    """Rebuilds capacity and activity features solely from durable room events."""

    def __init__(
        self,
        event_log: SQLiteRoomEventLog,
        clock: Clock,
        *,
        recent_window: timedelta = timedelta(hours=1),
    ) -> None:
        if recent_window <= timedelta(0):
            raise ValueError("recent_window must be positive")
        self._event_log = event_log
        self._clock = clock
        self._recent_window = recent_window

    def project(self, room_id: str) -> RoomFeatures:
        now = self._clock.now()
        events = self._event_log.events(room_id)
        recent_cutoff = now - self._recent_window
        activity = tuple(
            event
            for event in events
            if event.kind in {"chat.message_committed", "chat.reaction_committed"}
        )
        recent = tuple(event for event in activity if event.occurred_at >= recent_cutoff)

        offers = {
            event.payload["offer_id"]: event
            for event in events
            if event.kind == "conductor.offer_created"
        }
        allocated_offer_ids = {
            event.payload["offer_id"]
            for event in events
            if event.kind == "conductor.allocation_recorded"
        }
        pending_offer_count = sum(
            offer_id not in allocated_offer_ids
            and now <= datetime.fromisoformat(offer.payload["bid_deadline"])
            for offer_id, offer in offers.items()
        )

        task_ids = {
            grant["task"]["task_id"]
            for event in events
            if event.kind == "conductor.allocation_recorded"
            for grant in event.payload["grants"]
        }
        terminal_task_ids = {
            event.payload["task_id"]
            for event in events
            if event.kind == "hermano.revalidation_recorded"
            and event.payload["decision"] in {"pass", "withdraw", "defer"}
        }
        terminal_task_ids.update(
            event.payload["task_id"] for event in events if event.kind == "chat.reaction_committed"
        )
        terminal_task_ids.update(
            event.payload["task_id"] for event in events if event.kind == "generation.discarded"
        )
        generation_tasks = {
            event.payload["generation_id"]: event.payload["task_id"]
            for event in events
            if event.kind == "generation.started"
        }
        terminal_task_ids.update(
            generation_tasks[event.payload["generation_id"]]
            for event in events
            if event.kind == "chat.message_committed"
            and event.payload["generation_id"] in generation_tasks
        )
        active_task_ids = task_ids - terminal_task_ids
        in_flight_generation_count = sum(
            task_id in active_task_ids for task_id in generation_tasks.values()
        )

        return RoomFeatures(
            room_id=room_id,
            through_seq=0 if not events else events[-1].seq,
            observed_at=now,
            recent_message_count=sum(event.kind == "chat.message_committed" for event in recent),
            recent_reaction_count=sum(event.kind == "chat.reaction_committed" for event in recent),
            pending_offer_count=pending_offer_count,
            active_task_count=len(active_task_ids),
            in_flight_generation_count=in_flight_generation_count,
            last_activity_at=None if not activity else activity[-1].occurred_at,
        )

    def activity_after(self, room_id: str, seq: int) -> int:
        return sum(
            event.seq > seq and event.kind in {"chat.message_committed", "chat.reaction_committed"}
            for event in self._event_log.events(room_id)
        )


class RoomGateService:
    """Applies bounded, content-free offer and allocation rules."""

    def __init__(
        self,
        event_log: SQLiteRoomEventLog,
        clock: Clock,
        *,
        config: RoomGateConfig | None = None,
    ) -> None:
        self.config = config or RoomGateConfig()
        self._clock = clock
        self._features = RoomFeatureService(
            event_log,
            clock,
            recent_window=self.config.recent_window,
        )

    def assess_offer(self, room_id: str, *, offer_kind: str) -> RoomGateAssessment:
        features = self._features.project(room_id)
        denied: list[str] = []
        if features.recent_activity_count > self.config.maximum_recent_activity:
            denied.append("ROOM_ACTIVITY_BUDGET_EXHAUSTED")
        if features.pending_offer_count >= self.config.maximum_pending_offers:
            denied.append("PENDING_OFFER_CAPACITY_EXHAUSTED")
        if features.active_task_count >= self.config.maximum_active_tasks:
            denied.append("AUTHORING_CAPACITY_EXHAUSTED")
        if (
            offer_kind == "new_thread"
            and features.last_activity_at is not None
            and self._clock.now() - features.last_activity_at
            < self.config.minimum_new_thread_silence
        ):
            denied.append("NEW_THREAD_TOO_SOON")
        return RoomGateAssessment(
            stage="substantive_offer",
            allowed=not denied,
            reason_codes=tuple(denied or ("ROOM_ABSORBABLE", "CAPACITY_AVAILABLE")),
            features=features,
        )

    def assess_allocation(
        self,
        room_id: str,
        *,
        offer_kind: str,
        inspiration_seq: int,
        selected_count: int,
    ) -> RoomGateAssessment:
        features = self._features.project(room_id)
        activity_since_context = self._features.activity_after(room_id, inspiration_seq)
        denied: list[str] = []
        if features.active_task_count + selected_count > self.config.maximum_active_tasks:
            denied.append("AUTHORING_CAPACITY_EXHAUSTED")
        if offer_kind == "new_thread" and activity_since_context:
            denied.append("ROOM_CHANGED_DURING_BIDDING")
        return RoomGateAssessment(
            stage="light_allocation",
            allowed=not denied,
            reason_codes=tuple(denied or ("ROOM_STILL_ABSORBABLE", "CAPACITY_AVAILABLE")),
            features=features,
            activity_since_context=activity_since_context,
        )
