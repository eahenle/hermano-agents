"""Deterministic evaluation metrics projected from durable room events."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from hermano_agents.event_log import RoomEvent, SQLiteRoomEventLog


@dataclass(frozen=True)
class ParticipantMetrics:
    hermano_id: str
    offers_received: int
    bids: int
    passes: int
    defers: int
    grants: int
    messages: int
    reactions: int
    withdrawals: int
    timed_out_offers: int


@dataclass(frozen=True)
class RoomMetrics:
    room_id: str
    through_seq: int
    offer_count: int
    new_thread_offer_count: int
    reactive_offer_count: int
    grant_count: int
    message_count: int
    reaction_count: int
    crossed_completion_count: int
    participants: tuple[ParticipantMetrics, ...]


class RoomMetricsService:
    def __init__(self, event_log: SQLiteRoomEventLog) -> None:
        self._event_log = event_log

    def project(self, room_id: str) -> RoomMetrics:
        return project_room_metrics(room_id, self._event_log.events(room_id))


def project_room_metrics(
    room_id: str,
    events: Iterable[RoomEvent],
) -> RoomMetrics:
    events = tuple(events)
    counters: dict[str, dict[str, int]] = {}

    def participant(identifier: str) -> dict[str, int]:
        return counters.setdefault(
            identifier,
            {
                "offers_received": 0,
                "bids": 0,
                "passes": 0,
                "defers": 0,
                "grants": 0,
                "messages": 0,
                "reactions": 0,
                "withdrawals": 0,
                "timed_out_offers": 0,
            },
        )

    offers = tuple(event for event in events if event.kind == "conductor.offer_created")
    allocations = tuple(event for event in events if event.kind == "conductor.allocation_recorded")
    task_owners = {
        grant["task"]["task_id"]: grant["hermano_id"]
        for event in allocations
        for grant in event.payload["grants"]
    }
    for event in offers:
        for hermano_id in event.payload["recipient_ids"]:
            participant(hermano_id)["offers_received"] += 1
    for event in events:
        if event.kind == "hermano.bid_recorded":
            bucket = participant(event.payload["hermano_id"])
            decision_field = {
                "bid": "bids",
                "pass": "passes",
                "defer": "defers",
            }[event.payload["decision"]]
            bucket[decision_field] += 1
        elif event.kind == "conductor.allocation_recorded":
            for grant in event.payload["grants"]:
                participant(grant["hermano_id"])["grants"] += 1
            for hermano_id in event.payload["timed_out_hermano_ids"]:
                participant(hermano_id)["timed_out_offers"] += 1
        elif event.kind == "hermano.revalidation_recorded":
            if event.payload["decision"] == "withdraw":
                hermano_id = task_owners[event.payload["task_id"]]
                participant(hermano_id)["withdrawals"] += 1
        elif event.kind == "chat.message_committed":
            participant(event.payload["hermano_id"])["messages"] += 1
        elif event.kind == "chat.reaction_committed":
            participant(event.payload["hermano_id"])["reactions"] += 1

    participant_metrics = tuple(
        ParticipantMetrics(hermano_id=identifier, **values)
        for identifier, values in sorted(counters.items())
    )
    message_events = tuple(event for event in events if event.kind == "chat.message_committed")
    reaction_events = tuple(event for event in events if event.kind == "chat.reaction_committed")
    return RoomMetrics(
        room_id=room_id,
        through_seq=0 if not events else events[-1].seq,
        offer_count=len(offers),
        new_thread_offer_count=sum(event.payload["offer_kind"] == "new_thread" for event in offers),
        reactive_offer_count=sum(event.payload["offer_kind"] == "reactive" for event in offers),
        grant_count=sum(len(event.payload["grants"]) for event in allocations),
        message_count=len(message_events),
        reaction_count=len(reaction_events),
        crossed_completion_count=_crossed_completion_count(events),
        participants=participant_metrics,
    )


def _crossed_completion_count(events: tuple[RoomEvent, ...]) -> int:
    start_order = [
        event.payload["generation_id"] for event in events if event.kind == "generation.started"
    ]
    started = set(start_order)
    commit_order = [
        event.payload["generation_id"]
        for event in events
        if event.kind == "chat.message_committed" and event.payload["generation_id"] in started
    ]
    commit_positions = {generation_id: index for index, generation_id in enumerate(commit_order)}
    completed_start_order = [
        generation_id for generation_id in start_order if generation_id in commit_positions
    ]
    return sum(
        commit_positions[left] > commit_positions[right]
        for index, left in enumerate(completed_start_order)
        for right in completed_start_order[index + 1 :]
    )
