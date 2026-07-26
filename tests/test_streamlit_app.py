from __future__ import annotations

import unittest

try:
    from streamlit.testing.v1 import AppTest

    from streamlit_app import load_playback, message_markup
except ImportError:
    AppTest = None  # type: ignore[assignment,misc]


@unittest.skipIf(AppTest is None, "Streamlit UI extra is not installed")
class StreamlitPlaybackTest(unittest.TestCase):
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
        self.assertIn("Ana here", complete)
        self.assertNotIn("Cam checking in", complete)
        self.assertIn("Single-initiator new topic", complete)
        self.assertIn("Cam", complete)
        self.assertIn("cannot open a second message", complete)

    def test_ongoing_thread_shows_two_concurrent_authors(self) -> None:
        assert AppTest is not None
        app = AppTest.from_file("streamlit_app.py", default_timeout=20).run()
        app.radio[0].set_value("Ongoing thread").run()

        self.assertEqual(len(app.exception), 0)
        self.assertEqual(app.slider[0].max, 26)
        complete = "\n".join(element.value for element in app.markdown)
        self.assertIn("Concurrent replies on an ongoing thread", complete)
        self.assertIn("Riley", complete)
        self.assertIn("test cancellation first", complete)
        self.assertIn("small retryable background job", complete)
        self.assertIn("both messages may appear", complete)
        self.assertIn("replying to Riley", complete)
        self.assertIn("retries cannot duplicate work", complete)
        self.assertIn("concrete test plan", complete)
        self.assertNotIn("Ana here— Version 2.1 was published", complete)


if __name__ == "__main__":
    unittest.main()
