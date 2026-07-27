from __future__ import annotations

import unittest
from datetime import datetime, timezone
from typing import Any

from hermano_agents.codex_model import CodexInvocationError
from hermano_agents.live_chat import (
    LiveBot,
    LiveBotResult,
    LiveChatAgent,
    LiveChatMessage,
    select_bot_followup,
    select_room_result,
)


class FakeClient:
    def __init__(self, result: dict[str, Any]) -> None:
        self.result = result
        self.prompts: list[str] = []

    def complete(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        return self.result


class LiveChatAgentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.bot = LiveBot(
            bot_id="bot_a",
            display_name="Bot A",
            character_notes="Curious, direct, and collaborative.",
        )
        self.human_message = LiveChatMessage(
            author_id="human_you",
            author_name="You",
            text="Should we test the new scheduler?",
            emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
        )

    def test_bot_responds_from_actual_shared_history(self) -> None:
        client = FakeClient(
            {
                "action": "respond",
                "strength": 0.9,
                "reason_codes": ["direct question"],
                "message": "Bot A: Yes—I'd start with one retryable job.",
                "requests_other_bot_reply": True,
            }
        )
        agent = LiveChatAgent(self.bot, client)

        result = agent.respond(
            (self.human_message,),
            now=datetime(2026, 7, 27, 16, 0, 1, tzinfo=timezone.utc),
        )

        self.assertTrue(result.responded)
        assert result.message is not None
        self.assertEqual(result.message.text, "Yes—I'd start with one retryable job.")
        self.assertEqual(result.reason_codes, ("DIRECT_QUESTION",))
        self.assertIn("Should we test the new scheduler?", client.prompts[0])
        self.assertIn("competing with the other bot for one", client.prompts[0])
        self.assertEqual(result.message.reply_to_id, self.human_message.message_id)
        self.assertEqual(result.message.addressed_to, ("human_you", "bot_b"))
        self.assertTrue(result.requests_other_bot_reply)

    def test_bot_can_authentically_pass(self) -> None:
        agent = LiveChatAgent(
            self.bot,
            FakeClient(
                {
                    "action": "pass",
                    "strength": 0.1,
                    "reason_codes": ["nothing to add"],
                    "message": "",
                }
            ),
        )

        result = agent.respond((self.human_message,))

        self.assertFalse(result.responded)
        self.assertIsNone(result.message)
        self.assertEqual(result.reason_codes, ("NOTHING_TO_ADD",))

    def test_bot_can_follow_up_on_the_other_bot(self) -> None:
        bot_message = LiveChatMessage(
            author_id="bot_b",
            author_name="Bot B",
            text="I have a thought.",
            emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
        )
        client = FakeClient(
            {
                "action": "respond",
                "strength": 0.91,
                "reason_codes": ["important disagreement"],
                "message": "That misses the social cost.",
            }
        )
        agent = LiveChatAgent(self.bot, client)

        result = agent.respond(
            (self.human_message, bot_message),
            participation_mode="bot_followup",
        )

        self.assertTrue(result.responded)
        assert result.message is not None
        self.assertEqual(result.message.reply_to_id, bot_message.message_id)
        self.assertEqual(result.message.addressed_to, ("bot_b",))
        self.assertIn("respond directly to the other bot", client.prompts[0])

    def test_bot_cannot_reply_to_itself(self) -> None:
        own_message = LiveChatMessage(
            author_id="bot_a",
            author_name="Bot A",
            text="My prior message.",
            emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
        )
        agent = LiveChatAgent(self.bot, FakeClient({}))

        with self.assertRaisesRegex(ValueError, "own message"):
            agent.respond((self.human_message, own_message))

    def test_message_round_trip_preserves_reply_and_addressees(self) -> None:
        message = LiveChatMessage(
            author_id="human_you",
            author_name="You",
            text="Bot A, what do you think?",
            emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
            reply_to_id="prior-a",
            addressed_to=("bot_a",),
        )

        restored = LiveChatMessage.from_dict(message.as_dict())

        self.assertEqual(restored, message)

    def test_room_floor_selects_only_the_strongest_interested_bot(self) -> None:
        weaker = self._result(strength=0.75, text="Maybe.")
        stronger = self._result(strength=0.91, text="I have a sharper idea.")

        selected = select_room_result((weaker, stronger))

        self.assertIs(selected, stronger)
        self.assertIsNone(select_room_result((self._result(strength=0.4, text="Low interest."),)))

    def test_bot_followup_requires_strong_interest(self) -> None:
        self.assertIsNone(select_bot_followup(self._result(strength=0.8, text="Polite agreement.")))
        invited = self._result(strength=0.4, text="Answering a direct question.")
        self.assertIs(select_bot_followup(invited, directly_invited=True), invited)
        strong = self._result(strength=0.9, text="A meaningful objection.")
        self.assertIs(select_bot_followup(strong), strong)

    def test_invalid_strength_is_rejected(self) -> None:
        agent = LiveChatAgent(
            self.bot,
            FakeClient(
                {
                    "action": "respond",
                    "strength": 1.5,
                    "reason_codes": ["interest"],
                    "message": "Sure.",
                }
            ),
        )

        with self.assertRaisesRegex(CodexInvocationError, "between zero and one"):
            agent.respond((self.human_message,))

    def test_invalid_other_bot_invitation_flag_is_rejected(self) -> None:
        agent = LiveChatAgent(
            self.bot,
            FakeClient(
                {
                    "action": "respond",
                    "strength": 0.8,
                    "reason_codes": ["interest"],
                    "message": "Bot B, what do you think?",
                    "requests_other_bot_reply": "yes",
                }
            ),
        )

        with self.assertRaisesRegex(CodexInvocationError, "must be boolean"):
            agent.respond((self.human_message,))

    def _result(self, *, strength: float, text: str) -> LiveBotResult:
        return LiveBotResult(
            bot=self.bot,
            responded=True,
            strength=strength,
            reason_codes=("INTEREST",),
            message=LiveChatMessage(
                author_id="bot_a",
                author_name="Bot A",
                text=text,
                emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
            ),
        )


if __name__ == "__main__":
    unittest.main()
