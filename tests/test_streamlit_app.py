from __future__ import annotations

import unittest
from datetime import datetime, timezone

try:
    from streamlit.testing.v1 import AppTest

    from hermano_agents.live_chat import LiveChatMessage
    from streamlit_app import live_message_markup, load_playback, message_markup
except ImportError:
    AppTest = None  # type: ignore[assignment,misc]


@unittest.skipIf(AppTest is None, "Streamlit UI extra is not installed")
class StreamlitPlaybackTest(unittest.TestCase):
    def test_live_message_markup_is_one_safe_chat_block(self) -> None:
        message = LiveChatMessage(
            author_id="human_you",
            author_name="You",
            text="<script>hello</script>",
            emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
            addressed_to=("bot_a",),
        )

        markup = live_message_markup(message)

        self.assertNotIn("<script>", markup)
        self.assertIn("&lt;script&gt;hello&lt;/script&gt;", markup)
        self.assertIn('<span class="author">You</span>', markup)
        self.assertIn("addressed to Bot A", markup)

        bot_message = LiveChatMessage(
            author_id="bot_a",
            author_name="Bot A",
            text="Hello",
            emitted_at=datetime(2026, 7, 27, 16, 0, tzinfo=timezone.utc),
            reply_to_id=message.message_id,
            addressed_to=("human_you", "bot_b"),
        )
        bot_markup = live_message_markup(bot_message, (message, bot_message))
        self.assertIn('<div class="avatar" style="background:#5865F2">A</div>', bot_markup)
        self.assertIn("replying to You", bot_markup)
        self.assertIn("asks Bot B", bot_markup)

    def test_new_topic_message_is_one_contiguous_html_block(self) -> None:
        message = load_playback().messages[0]
        markup = message_markup(message)

        self.assertNotIn("\n", markup)
        self.assertNotIn("```", markup)
        self.assertIn('<div class="message-meta">', markup)
        self.assertIn(
            '<div class="message-text">Ana here— Version 2.1 was published.',
            markup,
        )

    def test_page_loads_and_slider_reveals_committed_messages(self) -> None:
        assert AppTest is not None
        app = AppTest.from_file("streamlit_app.py", default_timeout=20).run()
        self.assertEqual(len(app.exception), 0)
        maximum_seq = app.slider[0].max
        self.assertEqual(app.slider[0].value, maximum_seq)

        app.slider[0].set_value(maximum_seq - 1).run()
        before_messages = "\n".join(element.value for element in app.markdown)
        self.assertIn("No messages yet", before_messages)
        self.assertNotIn("Ana here", before_messages)

        app.slider[0].set_value(maximum_seq).run()
        complete = "\n".join(element.value for element in app.markdown)
        self.assertIn(
            "Evaluation metrics",
            [expander.label for expander in app.expander],
        )
        self.assertIn("Ana here", complete)
        self.assertNotIn("Cam checking in", complete)
        self.assertIn("Single-initiator new topic", complete)
        self.assertIn("Cam", complete)
        self.assertIn("cannot open a second message", complete)
        self.assertIn("FIXTURE", complete)

    def test_live_codex_requires_an_explicit_generation_click(self) -> None:
        assert AppTest is not None
        app = AppTest.from_file("streamlit_app.py", default_timeout=20).run()
        app.radio[1].set_value("Live Codex").run()

        self.assertEqual(len(app.exception), 0)
        self.assertEqual(len(app.button), 1)
        self.assertEqual(app.button[0].label, "Generate fictional playback")
        self.assertEqual(len(app.info), 1)
        self.assertIn("source reloads do not rerun Codex", app.info[0].value)
        self.assertEqual(len(app.slider), 0)

    def test_live_room_starts_with_exactly_three_participants_and_chat_input(self) -> None:
        assert AppTest is not None
        app = AppTest.from_file("streamlit_app.py", default_timeout=20).run()
        app.selectbox[0].set_value("Live room").run()

        self.assertEqual(len(app.exception), 0)
        content = "\n".join(element.value for element in app.markdown)
        self.assertIn("You + Bot A + Bot B", content)
        self.assertIn("Three-person live room", content)
        self.assertIn("Kick off the conversation", content)
        self.assertIn("Room messages grant one floor", app.caption[0].value)
        self.assertIn("no database, file, cache, or automatic save", app.caption[0].value)
        self.assertEqual(app.selectbox[1].label, "Reply target")
        self.assertEqual(
            app.selectbox[1].options,
            [
                "Room · most interested bot speaks",
                "Reply directly to Bot A",
                "Reply directly to Bot B",
                "Ask both bots explicitly",
            ],
        )
        self.assertEqual(len(app.chat_input), 1)
        self.assertEqual(app.chat_input[0].placeholder, "Write to the room")
        self.assertEqual([button.label for button in app.button], ["Reset room"])

    def test_ongoing_thread_shows_two_concurrent_authors(self) -> None:
        assert AppTest is not None
        app = AppTest.from_file("streamlit_app.py", default_timeout=20).run()
        app.radio[0].set_value("Ongoing thread").run()

        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.slider[0].max, 32)
        complete = "\n".join(element.value for element in app.markdown)
        self.assertIn("Concurrent replies on an ongoing thread", complete)
        self.assertIn("Riley", complete)
        self.assertIn("test cancellation first", complete)
        self.assertIn("small retryable background job", complete)
        self.assertIn("both messages may appear", complete)
        self.assertIn("replying to Riley", complete)
        self.assertIn("retries cannot duplicate work", complete)
        self.assertIn("concrete test plan", complete)
        self.assertIn("Cam reacted 🎉", complete)
        self.assertIn('<span class="reaction-pill">🎉 <span>Cam</span>', complete)
        self.assertNotIn("Ana here— Version 2.1 was published", complete)

        app.slider[0].set_value(31).run()
        before_reaction = "\n".join(element.value for element in app.markdown)
        self.assertNotIn('<span class="reaction-pill">', before_reaction)
        self.assertNotIn(
            "Evaluation metrics",
            [expander.label for expander in app.expander],
        )


if __name__ == "__main__":
    unittest.main()
