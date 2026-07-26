"""Human-readable playback projection for chat-oriented interfaces."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hermano_agents.event_log import RoomEvent
from hermano_agents.sandbox import DummyScenario, SandboxResult


@dataclass(frozen=True)
class PlaybackEvent:
    seq: int
    occurred_at: datetime
    kind: str
    category: str
    headline: str
    detail: str
    technical_payload: dict[str, Any]


@dataclass(frozen=True)
class PlaybackMessage:
    seq: int
    message_id: str
    hermano_id: str
    display_name: str
    emitted_at: datetime
    text: str
    provenance_ids: tuple[str, ...]
    thread_id: str | None
    reply_to_message_id: str | None
    reply_to_display_name: str | None


@dataclass(frozen=True)
class PlaybackParticipant:
    hermano_id: str
    display_name: str
    decision: str
    strength: float | None
    granted: bool
    message_count: int


@dataclass(frozen=True)
class Playback:
    room_id: str
    offer_kind: str
    thread_id: str | None
    title: str
    summary: str
    events: tuple[PlaybackEvent, ...]
    messages: tuple[PlaybackMessage, ...]
    participants: tuple[PlaybackParticipant, ...]

    @property
    def maximum_seq(self) -> int:
        return self.events[-1].seq if self.events else 0

    def visible_messages(self, through_seq: int) -> tuple[PlaybackMessage, ...]:
        return tuple(message for message in self.messages if message.seq <= through_seq)

    def visible_events(self, through_seq: int) -> tuple[PlaybackEvent, ...]:
        return tuple(event for event in self.events if event.seq <= through_seq)


def build_playback(result: SandboxResult, scenario: DummyScenario) -> Playback:
    names = {persona.hermano_id: persona.display_name for persona in scenario.personas}
    if scenario.trigger_author_id and scenario.trigger_author_name:
        names[scenario.trigger_author_id] = scenario.trigger_author_name
    message_authors = {
        message.message_id: names.get(message.hermano_id, message.hermano_id)
        for message in result.messages
    }
    bids = {bid.hermano_id: bid for bid in result.bids}
    messages = tuple(
        PlaybackMessage(
            seq=message.seq,
            message_id=message.message_id,
            hermano_id=message.hermano_id,
            display_name=names.get(message.hermano_id, message.hermano_id),
            emitted_at=message.emitted_at,
            text=message.text,
            provenance_ids=tuple(
                claim.provenance_id for claim in message.claims if claim.provenance_id is not None
            ),
            thread_id=message.thread_id,
            reply_to_message_id=message.reply_to_message_id,
            reply_to_display_name=message_authors.get(message.reply_to_message_id),
        )
        for message in result.messages
    )
    message_counts = {
        hermano_id: sum(message.hermano_id == hermano_id for message in messages)
        for hermano_id in names
    }
    granted_ids = {
        grant["hermano_id"]
        for event in result.events
        if event.kind == "conductor.allocation_recorded"
        for grant in event.payload["grants"]
    }
    participants = tuple(
        PlaybackParticipant(
            hermano_id=persona.hermano_id,
            display_name=persona.display_name,
            decision=bids[persona.hermano_id].decision.value,
            strength=bids[persona.hermano_id].strength,
            granted=persona.hermano_id in granted_ids,
            message_count=message_counts[persona.hermano_id],
        )
        for persona in scenario.personas
    )
    return Playback(
        room_id=result.room_id,
        offer_kind=scenario.offer_kind.value,
        thread_id=scenario.thread_id,
        title=scenario.observation.title,
        summary=scenario.observation.summary,
        events=tuple(_event_projection(event, names) for event in result.events),
        messages=messages,
        participants=participants,
    )


def _event_projection(event: RoomEvent, names: dict[str, str]) -> PlaybackEvent:
    payload = event.payload
    category = "system"
    headline = event.kind.replace(".", " ").replace("_", " ").title()
    detail = ""

    if event.kind == "scout_event.observed":
        category = "source"
        headline = "Scout noticed a new event"
        detail = payload["observation"]["title"]
    elif event.kind == "scout_event.normalized":
        category = "source"
        headline = "Source checked and normalized"
        detail = "The event passed schema and provenance checks."
    elif event.kind == "scout_event.queued":
        category = "conductor"
        headline = "Event entered the room queue"
        detail = "It is ready for the Conductor to consider."
    elif event.kind == "conductor.offer_created":
        category = "conductor"
        recipients = ", ".join(
            names.get(identifier, identifier) for identifier in payload["recipient_ids"]
        )
        headline = "Conductor opened a response window"
        detail = f"{recipients} may independently bid, pass, or defer."
    elif event.kind == "hermano.bid_recorded":
        category = "decision"
        name = names.get(payload["hermano_id"], payload["hermano_id"])
        if payload["decision"] == "bid":
            headline = f"{name} wants to join"
            detail = f"Interest strength {payload['strength']:.2f}."
        elif payload["decision"] == "pass":
            headline = f"{name} sits this one out"
            detail = "Low interest; no response will be forced."
        else:
            headline = f"{name} defers"
            detail = "The participant chose not to decide yet."
    elif event.kind == "conductor.allocation_recorded":
        category = "conductor"
        grantees = ", ".join(
            names.get(grant["hermano_id"], grant["hermano_id"]) for grant in payload["grants"]
        )
        headline = "Conductor allocated the floor"
        detail = f"Soft grants went to {grantees or 'no one'}."
    elif event.kind == "scheduler.task_claimed":
        category = "timing"
        hermano_id = payload["worker_id"].split(":")[-1]
        name = names.get(hermano_id, hermano_id)
        headline = f"{name}'s delay finished"
        detail = "A worker claimed the due authorship task."
    elif event.kind == "hermano.revalidation_recorded":
        category = "decision"
        hermano_id = payload["worker_id"].split(":")[-1]
        name = names.get(hermano_id, hermano_id)
        decision = payload["decision"].replace("_", " ")
        headline = f"{name} rechecked the room"
        detail = f"Current decision: {decision}."
    elif event.kind == "generation.started":
        category = "generation"
        name = names.get(payload["hermano_id"], payload["hermano_id"])
        headline = f"{name} started composing"
        detail = f"Context froze at room sequence {payload['context_cutoff_seq']}."
    elif event.kind == "generation.completed":
        category = "generation"
        name = names.get(payload["hermano_id"], payload["hermano_id"])
        headline = f"{name} finished composing"
        detail = "The grounded draft entered the message outbox."
    elif event.kind == "chat.message_committed":
        category = "message"
        name = names.get(payload["hermano_id"], payload["hermano_id"])
        if payload["generation_id"].startswith("human_input"):
            if payload.get("reply_to_message_id"):
                headline = f"{name} continued the thread"
                detail = "The committed message replied within the established thread."
            else:
                headline = f"{name} asked the room"
                detail = "This committed message opened a reactive response window."
        else:
            headline = f"{name}'s message appeared"
            detail = "The outbox committed it exactly once."

    return PlaybackEvent(
        seq=event.seq,
        occurred_at=event.occurred_at,
        kind=event.kind,
        category=category,
        headline=headline,
        detail=detail,
        technical_payload=event.as_dict(),
    )
