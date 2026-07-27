"""Durable conversation-thread projections rebuilt from committed room events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from hermano_agents.event_log import SQLiteRoomEventLog


class ThreadState(str, Enum):
    ACTIVE = "active"


@dataclass(frozen=True)
class ConversationThread:
    thread_id: str
    room_id: str
    state: ThreadState
    label: str
    opened_by_message_id: str
    message_ids: tuple[str, ...]
    reaction_ids: tuple[str, ...]
    related_event_ids: tuple[str, ...]
    last_activity_at: datetime
    version: int


class ThreadProjectionService:
    """Projects thread membership from the append-only chat commit log."""

    def __init__(self, event_log: SQLiteRoomEventLog) -> None:
        self._event_log = event_log

    def all(self, room_id: str) -> tuple[ConversationThread, ...]:
        grouped: dict[str, dict[str, list[dict[str, object]]]] = {}
        for event in self._event_log.events(room_id):
            if event.kind not in {
                "chat.message_committed",
                "chat.reaction_committed",
            }:
                continue
            thread_id = event.payload.get("thread_id")
            if not thread_id:
                continue
            thread_events = grouped.setdefault(
                str(thread_id),
                {"messages": [], "reactions": []},
            )
            if event.kind == "chat.message_committed":
                thread_events["messages"].append(
                    {
                        "message_id": event.payload["message_id"],
                        "text": event.payload["text"],
                        "emitted_at": event.payload["emitted_at"],
                        "related_event_id": event.payload.get("related_event_id"),
                    }
                )
            else:
                thread_events["reactions"].append(
                    {
                        "reaction_id": event.payload["reaction_id"],
                        "emitted_at": event.payload["emitted_at"],
                    }
                )

        projections = []
        for thread_id, thread_events in grouped.items():
            messages = thread_events["messages"]
            reactions = thread_events["reactions"]
            if not messages:
                continue
            first = messages[0]
            related_event_ids = tuple(
                dict.fromkeys(
                    str(message["related_event_id"])
                    for message in messages
                    if message["related_event_id"]
                )
            )
            projections.append(
                ConversationThread(
                    thread_id=thread_id,
                    room_id=room_id,
                    state=ThreadState.ACTIVE,
                    label=_thread_label(str(first["text"])),
                    opened_by_message_id=str(first["message_id"]),
                    message_ids=tuple(str(message["message_id"]) for message in messages),
                    reaction_ids=tuple(str(reaction["reaction_id"]) for reaction in reactions),
                    related_event_ids=related_event_ids,
                    last_activity_at=max(
                        [
                            datetime.fromisoformat(str(messages[-1]["emitted_at"])),
                            *(
                                datetime.fromisoformat(str(reaction["emitted_at"]))
                                for reaction in reactions
                            ),
                        ]
                    ),
                    version=len(messages) + len(reactions),
                )
            )
        return tuple(
            sorted(
                projections,
                key=lambda thread: (thread.last_activity_at, thread.thread_id),
            )
        )

    def get(self, room_id: str, thread_id: str) -> ConversationThread:
        for thread in self.all(room_id):
            if thread.thread_id == thread_id:
                return thread
        raise KeyError(f"unknown thread {thread_id!r} in room {room_id!r}")


def _thread_label(text: str) -> str:
    normalized = " ".join(text.split())
    if len(normalized) <= 80:
        return normalized
    return f"{normalized[:77].rstrip()}..."
