"""Deterministic Option A persona adapter for sandbox development."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from hermano_agents.authoring import RevalidationAction
from hermano_agents.chat import OutputClaim, OutputClaimKind
from hermano_agents.coordination import BidActionClass, BidDecision
from hermano_agents.event_log import RoomSnapshot
from hermano_agents.scout_events import ScoutObservation


@dataclass(frozen=True)
class DummyPersona:
    hermano_id: str
    display_name: str
    interest_keywords: tuple[str, ...]
    bid_strength: float
    voice_prefix: str
    consented: bool
    character_notes: str = "A fictional group-chat participant with no real-person source."

    def __post_init__(self) -> None:
        if not self.hermano_id.strip() or not self.display_name.strip():
            raise ValueError("dummy persona identifiers must not be blank")
        if not self.consented:
            raise ValueError("dummy sandbox personas must be explicitly consented")
        if not 0 <= self.bid_strength <= 1:
            raise ValueError("bid_strength must be between zero and one")
        if not self.interest_keywords:
            raise ValueError("dummy persona needs at least one interest keyword")
        if not self.voice_prefix.strip():
            raise ValueError("voice_prefix must not be blank")
        if not self.character_notes.strip():
            raise ValueError("character_notes must not be blank")


@dataclass(frozen=True)
class DummyBidOutput:
    decision: BidDecision
    reason_codes: tuple[str, ...]
    action_class: BidActionClass | None = None
    strength: float | None = None
    coarse_intent: str | None = None
    redundancy_key: str | None = None


@dataclass(frozen=True)
class DummyRevalidationOutput:
    decision: RevalidationAction
    reason_codes: tuple[str, ...]


@dataclass(frozen=True)
class DummyDraft:
    chunks: tuple[str, ...]
    claims: tuple[OutputClaim, ...]

    @property
    def text(self) -> str:
        return "".join(self.chunks)


class DummyPersonaModel:
    """One deterministic adapter owns attention, action, and voice for one Hermano."""

    model_version = "dummy-option-a-v1"
    prompt_template_version = "dummy-speak-v1"

    def __init__(self, persona: DummyPersona) -> None:
        self.persona = persona

    def decide_bid(self, observation: ScoutObservation) -> DummyBidOutput:
        searchable = f"{observation.title} {observation.summary}".casefold()
        matched = [
            keyword
            for keyword in self.persona.interest_keywords
            if keyword.casefold() in searchable
        ]
        if not matched:
            return DummyBidOutput(
                decision=BidDecision.PASS,
                reason_codes=("LOW_INTEREST",),
            )
        return DummyBidOutput(
            decision=BidDecision.BID,
            reason_codes=("SUBJECT_INTEREST", "GROUP_RELEVANCE"),
            action_class=BidActionClass.START_OR_BRIDGE,
            strength=self.persona.bid_strength,
            coarse_intent=f"connect the event to the group's interest in {matched[0]}",
            redundancy_key=f"{self.persona.hermano_id}:{matched[0].casefold()}",
        )

    def decide_reactive_bid(
        self,
        trigger_text: str,
        observation: ScoutObservation,
    ) -> DummyBidOutput:
        output = self.decide_bid(observation)
        if output.decision != BidDecision.BID:
            return output
        return DummyBidOutput(
            decision=BidDecision.BID,
            reason_codes=("THREAD_INTEREST", "RESPONSE_RELEVANCE"),
            action_class=BidActionClass.RESPOND_OR_REACT,
            strength=output.strength,
            coarse_intent=f"respond to the ongoing discussion about {trigger_text[:80]}",
            redundancy_key=f"reply:{self.persona.hermano_id}",
        )

    def decide_reaction_bid(self) -> DummyBidOutput:
        return DummyBidOutput(
            decision=BidDecision.BID,
            reason_codes=("THREAD_INTEREST", "LIGHTWEIGHT_ACKNOWLEDGEMENT"),
            action_class=BidActionClass.RESPOND_OR_REACT,
            strength=self.persona.bid_strength,
            coarse_intent="acknowledge the completed exchange without another message",
            redundancy_key=f"reaction:{self.persona.hermano_id}",
        )

    def revalidate(
        self,
        current_context: RoomSnapshot,
        *,
        inspiration_cutoff_seq: int,
    ) -> DummyRevalidationOutput:
        later_messages = [
            event
            for event in current_context.events
            if event.kind == "chat.message_committed" and event.seq > inspiration_cutoff_seq
        ]
        if later_messages:
            return DummyRevalidationOutput(
                decision=RevalidationAction.WITHDRAW,
                reason_codes=("ALREADY_COVERED",),
            )
        return DummyRevalidationOutput(
            decision=RevalidationAction.START_THREAD,
            reason_codes=("EVENT_STILL_RELEVANT",),
        )

    def revalidate_reactive(
        self,
        current_context: RoomSnapshot,
        *,
        inspiration_cutoff_seq: int,
    ) -> DummyRevalidationOutput:
        later_messages = [
            event
            for event in current_context.events
            if event.kind == "chat.message_committed" and event.seq > inspiration_cutoff_seq
        ]
        if later_messages:
            return DummyRevalidationOutput(
                decision=RevalidationAction.WITHDRAW,
                reason_codes=("QUESTION_ALREADY_ANSWERED",),
            )
        return DummyRevalidationOutput(
            decision=RevalidationAction.REPLY,
            reason_codes=("THREAD_STILL_ACTIVE",),
        )

    def stream_speech(self, observation: ScoutObservation) -> DummyDraft:
        factual_claim = observation.facts[0]
        fact_text = factual_claim.claim
        opinion_text = "the scheduler API looks worth trying"
        text = f"{self.persona.voice_prefix} {fact_text}. I think {opinion_text}."
        chunks = tuple(_word_chunks(text))
        return DummyDraft(
            chunks=chunks,
            claims=(
                OutputClaim(
                    text=fact_text,
                    kind=OutputClaimKind.EXTERNAL_FACT,
                    provenance_id=factual_claim.provenance_id,
                ),
                OutputClaim(
                    text=opinion_text,
                    kind=OutputClaimKind.OPINION,
                ),
            ),
        )

    def stream_reactive_speech(self, *, followup: bool = False) -> DummyDraft:
        if followup:
            opinion_text = (
                "I'd first verify that retries cannot duplicate work, then test "
                "cancellation while a job is already running."
            )
        elif self.persona.hermano_id == "hermano_cam":
            opinion_text = (
                "I'd test cancellation first; scheduler integrations often reveal "
                "their awkward edges when work is already in flight."
            )
        else:
            opinion_text = (
                "I'd start with one small retryable background job so the failure "
                "behavior is easy to observe."
            )
        return DummyDraft(
            chunks=tuple(_word_chunks(opinion_text)),
            claims=(
                OutputClaim(
                    text=opinion_text,
                    kind=OutputClaimKind.OPINION,
                ),
            ),
        )


def _word_chunks(text: str) -> Iterator[str]:
    words = text.split(" ")
    for index, word in enumerate(words):
        yield word if index == len(words) - 1 else f"{word} "
