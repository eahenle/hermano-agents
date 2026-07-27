from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hermano_agents import (
    DummySandboxRunner,
    SQLiteRoomEventLog,
    ThreadProjectionService,
    ThreadState,
    load_dummy_scenario,
)

DATA_DIRECTORY = Path(__file__).parents[1] / "src" / "hermano_agents" / "data"


class ThreadProjectionTest(unittest.TestCase):
    def test_reactive_thread_rebuilds_after_database_restart(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-reactive-sandbox.json")
        with tempfile.TemporaryDirectory() as temporary_directory:
            database = Path(temporary_directory) / "events.sqlite3"
            with DummySandboxRunner(scenario, database=database) as runner:
                result = runner.run()

            reopened = SQLiteRoomEventLog(database)
            try:
                thread = ThreadProjectionService(reopened).get(
                    scenario.room_id,
                    "thread_scheduler",
                )
            finally:
                reopened.close()

        self.assertEqual(thread.state, ThreadState.ACTIVE)
        self.assertEqual(thread.opened_by_message_id, "message_riley_question")
        self.assertEqual(
            thread.message_ids,
            tuple(message.message_id for message in result.messages),
        )
        self.assertEqual(thread.version, 7)
        self.assertEqual(
            thread.reaction_ids,
            tuple(reaction.reaction_id for reaction in result.reactions),
        )
        self.assertEqual(thread.last_activity_at, result.reactions[-1].emitted_at)

    def test_new_topic_commit_opens_stable_thread_with_source_event(self) -> None:
        scenario = load_dummy_scenario(DATA_DIRECTORY / "dummy-sandbox.json")
        with DummySandboxRunner(scenario) as runner:
            result = runner.run()
            threads = ThreadProjectionService(runner.event_log).all(scenario.room_id)

        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0].message_ids, (result.messages[0].message_id,))
        self.assertEqual(threads[0].reaction_ids, ())
        self.assertEqual(
            threads[0].related_event_ids,
            (result.messages[0].related_event_id,),
        )
        self.assertTrue(threads[0].thread_id.startswith("thread_"))


if __name__ == "__main__":
    unittest.main()
