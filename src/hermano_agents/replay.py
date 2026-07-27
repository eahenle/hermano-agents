"""Causal replay episodes built from immutable authorship contexts."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from hermano_agents.event_log import RoomEvent, SQLiteRoomEventLog
from hermano_agents.wire import (
    REPLAY_EPISODE_WIRE_VERSION,
    WireContract,
    validate_wire_document,
)


@dataclass(frozen=True)
class ReplayEpisode:
    room_id: str
    episode_id: str
    action: str
    hermano_id: str
    decision_seq: int
    context_cutoff_seq: int
    context_hash: str
    outcome_seq: int
    thread_id: str | None
    target_message_id: str | None
    output: str
    policy_version: str
    consent_version: str
    context_events: tuple[RoomEvent, ...]

    def as_dict(self, *, include_context: bool = True) -> dict[str, Any]:
        document = {
            "schema_version": REPLAY_EPISODE_WIRE_VERSION,
            "room_id": self.room_id,
            "episode_id": self.episode_id,
            "action": self.action,
            "hermano_id": self.hermano_id,
            "decision_seq": self.decision_seq,
            "context_cutoff_seq": self.context_cutoff_seq,
            "context_hash": self.context_hash,
            "outcome_seq": self.outcome_seq,
            "thread_id": self.thread_id,
            "target_message_id": self.target_message_id,
            "output": self.output,
            "policy_version": self.policy_version,
            "consent_version": self.consent_version,
            "context_events": (
                [event.as_dict() for event in self.context_events] if include_context else []
            ),
        }
        validate_wire_document(document, WireContract.REPLAY_EPISODE_V1)
        return document


class CausalReplayService:
    """Exports only context that was frozen before an agent acted."""

    def __init__(self, event_log: SQLiteRoomEventLog) -> None:
        self._event_log = event_log

    def episodes(self, room_id: str) -> tuple[ReplayEpisode, ...]:
        events = self._event_log.events(room_id)
        generation_starts = {
            event.payload["generation_id"]: event
            for event in events
            if event.kind == "generation.started"
        }
        revalidations = {
            event.payload["task_id"]: event
            for event in events
            if event.kind == "hermano.revalidation_recorded"
        }
        episodes: list[ReplayEpisode] = []
        for outcome in events:
            if outcome.kind == "chat.message_committed":
                start = generation_starts.get(outcome.payload["generation_id"])
                if start is None:
                    continue
                episodes.append(self._message_episode(room_id, outcome, start))
            elif outcome.kind == "chat.reaction_committed":
                revalidation = revalidations[outcome.payload["task_id"]]
                episodes.append(self._reaction_episode(room_id, outcome, revalidation))
        return tuple(episodes)

    def export_jsonl(self, room_id: str, *, include_context: bool = True) -> str:
        return "\n".join(
            json.dumps(
                episode.as_dict(include_context=include_context),
                sort_keys=True,
                ensure_ascii=False,
            )
            for episode in self.episodes(room_id)
        )

    def _message_episode(
        self,
        room_id: str,
        outcome: RoomEvent,
        start: RoomEvent,
    ) -> ReplayEpisode:
        cutoff = int(start.payload["context_cutoff_seq"])
        return self._episode(
            room_id=room_id,
            outcome=outcome,
            decision=start,
            action="message",
            hermano_id=outcome.payload["hermano_id"],
            cutoff=cutoff,
            context_hash=start.payload["context_hash"],
            thread_id=outcome.payload.get("thread_id"),
            target_message_id=outcome.payload.get("reply_to_message_id"),
            output=outcome.payload["text"],
        )

    def _reaction_episode(
        self,
        room_id: str,
        outcome: RoomEvent,
        revalidation: RoomEvent,
    ) -> ReplayEpisode:
        context = revalidation.payload["authorship_context_ref"]
        return self._episode(
            room_id=room_id,
            outcome=outcome,
            decision=revalidation,
            action="reaction",
            hermano_id=outcome.payload["hermano_id"],
            cutoff=int(context["seq"]),
            context_hash=context["hash"],
            thread_id=outcome.payload.get("thread_id"),
            target_message_id=outcome.payload["target_message_id"],
            output=outcome.payload["reaction"],
        )

    def _episode(
        self,
        *,
        room_id: str,
        outcome: RoomEvent,
        decision: RoomEvent,
        action: str,
        hermano_id: str,
        cutoff: int,
        context_hash: str,
        thread_id: str | None,
        target_message_id: str | None,
        output: str,
    ) -> ReplayEpisode:
        snapshot = self._event_log.snapshot(room_id, through_seq=cutoff)
        if snapshot.content_hash != context_hash:
            raise RuntimeError("replay context hash does not match the frozen decision")
        digest = hashlib.sha256(
            json.dumps(
                [room_id, outcome.event_id, cutoff],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()[:24]
        return ReplayEpisode(
            room_id=room_id,
            episode_id=f"replay_{digest}",
            action=action,
            hermano_id=hermano_id,
            decision_seq=decision.seq,
            context_cutoff_seq=cutoff,
            context_hash=context_hash,
            outcome_seq=outcome.seq,
            thread_id=thread_id,
            target_message_id=target_message_id,
            output=output,
            policy_version=outcome.policy_version,
            consent_version=outcome.consent_version,
            context_events=snapshot.events,
        )
