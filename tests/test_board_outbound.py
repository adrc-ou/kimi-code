"""The board's outbound requests, and the two agreements that keep them meaningful.

A request is the only thing this container can push at the host, and it is the only place the board
claims to have *done* something rather than observed something, so the failure modes here are all
versions of the same lie: an operator presses a key, the screen says it was asked for, and nobody
was ever told.

Three claims hold this file up:

**A request that was not written is not reported as written.** The channel returns the reason and
the panel shows it; nothing raises, because a board that dies over a file it cannot open is a
worse outcome than a board that says the ask failed.

**An answer belongs to exactly one request.** Matching on the id is what keeps last minute's verdict
from answering this minute's keystroke, and ids have to be distinct within a run for that to mean
anything.

**The board and the collector want the same verbs.** They are two files on two sides of a container
boundary, and a list maintained in both places drifts the first time one is edited. Checked against
the collector module rather than against a copy of its contents.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

import helpers  # noqa: E402

from board import outbound  # noqa: E402


class RequestsWritten(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "board-requests.jsonl"
        self.channel = outbound.RequestChannel(self.path)

    def lines(self):
        if not self.path.exists():
            return []
        return [json.loads(line) for line in
                self.path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_one_request_costs_one_line_naming_the_action(self):
        entry, why = self.channel.ask("keepawake")
        self.assertEqual(why, "")
        self.assertIsNotNone(entry)
        self.assertEqual(self.lines(), [{"action": "keepawake", "id": entry.id, "service": ""}])

    def test_a_request_that_names_a_service_carries_it(self):
        # The collector has to know *which* container's log to fetch, and it refuses a service it
        # did not see in `compose ps`, so the name has to survive the trip verbatim.
        self.channel.ask("logs", service="model-proxy")
        self.assertEqual(self.lines()[0]["service"], "model-proxy")

    def test_an_unknown_verb_is_refused_before_anything_is_written(self):
        entry, why = self.channel.ask("rm_the_stack")
        self.assertIsNone(entry, "the board will ask for anything it is asked to ask for")
        self.assertIn("not something the host takes requests for", why)
        self.assertEqual(self.lines(), [], "a refused request still reached the file")

    def test_a_write_that_fails_is_a_sentence_rather_than_an_exception(self):
        # A directory as the target: `open()` refuses with IsADirectoryError, an OSError, which is
        # the shape every real failure here takes (read-only tmpfs, missing parent, full disk).
        blocked = Path(self.dir.name) / "blocked"
        blocked.mkdir()
        entry, why = outbound.RequestChannel(blocked).ask("drain")
        self.assertIsNone(entry)
        self.assertTrue(why.startswith("not sent:"), why)

    def test_ids_distinct_within_a_run_so_a_stale_answer_cannot_answer_a_fresh_ask(self):
        first, _ = self.channel.ask("keepawake")
        second, _ = self.channel.ask("keepawake")
        self.assertNotEqual(first.id, second.id)

    def test_the_file_grows_rather_than_replaces(self):
        # The collector reads and truncates, so each ask has to survive until that happens; a
        # channel that rewrote the file would drop an action the operator asked for one keystroke
        # earlier.
        self.channel.ask("keepawake")
        self.channel.ask("logs", service="kimi-agent")
        self.assertEqual([row["action"] for row in self.lines()], ["keepawake", "logs"])


class AnswersMatched(unittest.TestCase):
    def answer(self, **over):
        from ui.model.dashboard import HostAction

        base = {"action": "logs", "id": "0007", "ok": True}
        return HostAction(**{**base, **over})

    def test_an_answer_counts_only_for_the_request_that_asked_for_it(self):
        found = outbound.answer_for((self.answer(),), "logs", "0007")
        self.assertIsNotNone(found)
        self.assertIsNone(outbound.answer_for((self.answer(),), "logs", "0008"),
                          "a verdict for the previous keystroke answered this one")

    def test_no_pending_request_matches_nothing(self):
        # `asked_id()` is empty until the operator asks; an empty id must not find the newest answer
        # sitting in the model, which would paint last run's result as this one's.
        self.assertIsNone(outbound.answer_for((self.answer(),), "logs", ""))

    def test_an_action_asks_about_its_own_answer_only(self):
        rows = (self.answer(action="keepawake"), self.answer(action="logs"))
        self.assertEqual(outbound.answer_for(rows, "logs", "0007").action, "logs")


class BothSidesNameTheSameThings(unittest.TestCase):
    """The two files on either side of the boundary have to agree, and neither can see the other."""

    def setUp(self):
        self.collector = helpers.load_script("harness_snapshot_for_agreement",
                                             Path("tools/harness_snapshot.py"))

    def test_the_board_offers_exactly_what_the_collector_will_take(self):
        self.assertEqual(
            set(outbound.REQUESTABLE), set(self.collector.ALLOWED_ACTIONS),
            "a verb one side knows and the other refuses is an action that never lands")

    def test_the_board_writes_where_the_collector_reads(self):
        import board.runtime as board_runtime

        self.assertEqual(board_runtime.HOST_REQUESTS, self.collector.REQUESTS_PATH,
                         "the two halves of one channel pointed at two different files")

    def test_the_collector_reads_the_file_the_launcher_created_for_it(self):
        # The request path is the snapshot path's sibling, so one `mkdir -p` and one tmpfs hold both
        # directions; a third location would be a file nothing sweeps.
        snap = Path(self.collector.SNAPSHOT_PATH)
        self.assertEqual(snap.parent, Path(self.collector.REQUESTS_PATH).parent)


if __name__ == "__main__":
    unittest.main()
