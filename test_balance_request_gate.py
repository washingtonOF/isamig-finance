"""Gate must not clobber a refresh request written during a sync.

All scenarios are simulated against an in-memory fake Firestore: no
bank API, no real Firestore, no secrets. Covered: normal flow, a new
request written during the sync, simultaneous runs, sync/mark
failure, re-execution, retry, and an old request followed by a new
one.
"""
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import balance_request_gate as gate


class FakeRef:
    """Stateful document: writes actually change the stored data."""

    def __init__(self, data):
        self.data = dict(data)
        self.writes = []  # direct (non-transactional) writes

    def get(self, transaction=None):
        return SimpleNamespace(to_dict=lambda: dict(self.data))

    def set(self, payload, merge=False):
        self.writes.append((payload, merge))
        if merge:
            self.data.update(payload)
        else:
            self.data = dict(payload)


class FakeTxn:
    def __init__(self, db):
        self.db = db
        self.writes = []

    def set(self, ref, payload, merge=False):
        if self.db.fail_next_txn_write:
            self.db.fail_next_txn_write = False
            raise RuntimeError("simulated Firestore failure")
        self.writes.append((ref, payload, merge))
        if merge:
            ref.data.update(payload)
        else:
            ref.data = dict(payload)


class FakeDb:
    def __init__(self, data):
        self.ref = FakeRef(data)
        self.txn = FakeTxn(self)
        self.fail_next_txn_write = False

    def collection(self, name):
        assert name == gate.REQUEST_COLLECTION
        return SimpleNamespace(document=lambda doc: self.ref)

    def transaction(self):
        return self.txn


STUB_FIRESTORE = SimpleNamespace(
    SERVER_TIMESTAMP="SERVER_TIMESTAMP",
    transactional=lambda fn: lambda txn: fn(txn),
)

NOW = datetime.now(timezone.utc)


def pending(age_minutes=5):
    return {"status": "pending", "requestedAt": NOW - timedelta(minutes=age_minutes)}


def mark(db, stamp):
    with patch.object(gate, "firestore", STUB_FIRESTORE):
        return gate.mark_done_result(db, stamp=stamp)


class DecideTests(unittest.TestCase):
    def test_schedule_pending_recent_syncs_with_stamp(self):
        db = FakeDb(pending())
        sync, stamp = gate.decide("schedule", db)
        self.assertTrue(sync)
        self.assertEqual(stamp, gate._stamp(db.ref.data))

    def test_schedule_stale_or_done_does_not_sync_and_emits_no_stamp(self):
        # A request that is not synced must not hand out a stamp that
        # mark-done could later use to conclude it without a sync.
        self.assertEqual(gate.decide("schedule", FakeDb(pending(60 * 25))), (False, ""))
        self.assertEqual(
            gate.decide("schedule", FakeDb({"status": "done", "requestedAt": NOW})),
            (False, ""),
        )
        self.assertEqual(gate.decide("schedule", FakeDb({})), (False, ""))

    def test_schedule_future_dated_request_does_not_sync_forever(self):
        far_future = {"status": "pending", "requestedAt": NOW + timedelta(hours=2)}
        self.assertEqual(gate.decide("schedule", FakeDb(far_future)), (False, ""))
        # Small clock skew is still a real request.
        slight = {"status": "pending", "requestedAt": NOW + timedelta(minutes=1)}
        sync, stamp = gate.decide("schedule", FakeDb(slight))
        self.assertTrue(sync)
        self.assertEqual(stamp, gate._stamp(slight))

    def test_dispatch_syncs_and_captures_pending_stamp(self):
        db = FakeDb(pending())
        sync, stamp = gate.decide("workflow_dispatch", db)
        self.assertTrue(sync)
        self.assertEqual(stamp, gate._stamp(db.ref.data))

    def test_dispatch_without_pending_syncs_with_empty_stamp(self):
        done = {"status": "done", "requestedAt": NOW, "processedAt": NOW}
        self.assertEqual(gate.decide("workflow_dispatch", FakeDb(done)), (True, ""))
        self.assertEqual(gate.decide("push", FakeDb({})), (True, ""))

    def test_dispatch_capture_failure_still_syncs_with_empty_stamp(self):
        class BrokenDb:
            def collection(self, name):
                raise RuntimeError("simulated Firestore outage")

        self.assertEqual(gate.decide("workflow_dispatch", BrokenDb()), (True, ""))

    def test_unknown_event_never_syncs(self):
        self.assertEqual(gate.decide("pull_request", FakeDb(pending())), (False, ""))


class MarkDoneTests(unittest.TestCase):
    def test_normal_flow_marks_only_the_captured_request(self):
        db = FakeDb(pending())
        sync, stamp = gate.decide("schedule", db)
        self.assertTrue(sync)
        # Simulated successful sync happens here.
        self.assertEqual(mark(db, stamp), "marked")
        self.assertEqual(db.ref.data["status"], "done")
        self.assertEqual(len(db.txn.writes), 1)
        self.assertEqual(db.ref.writes, [])  # no unconditional write path

    def test_new_request_during_sync_is_preserved(self):
        db = FakeDb(pending(age_minutes=30))
        _, captured = gate.decide("schedule", db)
        # Portal writes a newer request while the sync is running.
        db.ref.data = pending(age_minutes=1)
        self.assertEqual(mark(db, captured), "preserved_pending")
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(db.txn.writes, [])
        # Next run serves the preserved request and concludes it.
        sync, next_stamp = gate.decide("schedule", db)
        self.assertTrue(sync)
        self.assertNotEqual(next_stamp, captured)
        self.assertEqual(mark(db, next_stamp), "marked")
        self.assertEqual(db.ref.data["status"], "done")

    def test_old_then_new_request_each_concluded_by_its_own_run(self):
        db = FakeDb(pending(age_minutes=50))
        _, old_stamp = gate.decide("schedule", db)
        self.assertEqual(mark(db, old_stamp), "marked")
        # A new click after the first sync is a fresh pending request.
        db.ref.data = pending(age_minutes=0)
        sync, new_stamp = gate.decide("schedule", db)
        self.assertTrue(sync)
        self.assertNotEqual(new_stamp, old_stamp)
        # The old run retrying its mark-done must not conclude the new one.
        self.assertEqual(mark(db, old_stamp), "preserved_pending")
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(mark(db, new_stamp), "marked")
        self.assertEqual(db.ref.data["status"], "done")

    def test_simultaneous_runs_same_stamp_mark_once(self):
        db = FakeDb(pending())
        _, stamp_a = gate.decide("schedule", db)
        _, stamp_b = gate.decide("workflow_dispatch", db)
        self.assertEqual(stamp_a, stamp_b)
        # Both syncs succeed; both mark-done calls race.
        self.assertEqual(mark(db, stamp_a), "marked")
        processed_at = NOW + timedelta(minutes=2)
        db.ref.data["processedAt"] = processed_at  # server timestamp resolved
        self.assertEqual(mark(db, stamp_b), "already_done")
        self.assertEqual(len(db.txn.writes), 1)
        self.assertEqual(db.ref.data["processedAt"], processed_at)

    def test_simultaneous_new_request_wins_transaction_retry(self):
        # Firestore retries a contended transaction and the function
        # re-reads: a request written mid-transaction must be seen.
        db = FakeDb(pending(age_minutes=30))
        _, captured = gate.decide("schedule", db)
        attempts = []

        def retrying_transactional(fn):
            def run(txn):
                attempts.append(1)
                fn(txn)  # first attempt reads the old request
                # Contention: a newer request commits before ours.
                db.ref.data = pending(age_minutes=1)
                db.txn.writes.clear()
                return fn(txn)  # retry re-reads and must preserve it

            return run

        stub = SimpleNamespace(
            SERVER_TIMESTAMP="SERVER_TIMESTAMP", transactional=retrying_transactional
        )
        with patch.object(gate, "firestore", stub):
            result = gate.mark_done_result(db, stamp=captured)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(result, "preserved_pending")
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(db.txn.writes, [])

    def test_empty_stamp_marks_nothing(self):
        db = FakeDb(pending())
        self.assertEqual(mark(db, ""), "no_stamp")
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(db.txn.writes, [])
        self.assertEqual(db.ref.writes, [])

    def test_missing_stamp_is_refused_without_any_write(self):
        db = FakeDb(pending())
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            with self.assertRaises(ValueError):
                gate.mark_done_result(db, stamp=None)
            with self.assertRaises(ValueError):
                gate.mark_done(db)  # legacy unconditional call is gone
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(db.txn.writes, [])
        self.assertEqual(db.ref.writes, [])

    def test_malformed_stamp_is_refused_without_any_write(self):
        db = FakeDb(pending())
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            with self.assertRaises(ValueError):
                gate.mark_done_result(db, stamp="not-a-timestamp")
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(db.txn.writes, [])

    def test_superseded_and_missing_requests_are_not_rewritten(self):
        newer_done = {"status": "done", "requestedAt": NOW, "processedAt": NOW}
        db = FakeDb(newer_done)
        old_stamp = gate._stamp(pending(age_minutes=30))
        self.assertEqual(mark(db, old_stamp), "superseded")
        self.assertEqual(db.ref.data, newer_done)
        self.assertEqual(db.txn.writes, [])

        empty = FakeDb({})
        self.assertEqual(mark(empty, old_stamp), "missing")
        self.assertEqual(empty.txn.writes, [])

    def test_mark_done_bool_wrapper(self):
        db = FakeDb(pending())
        stamp = gate._stamp(db.ref.data)
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            self.assertTrue(gate.mark_done(db, stamp=stamp))
            self.assertFalse(gate.mark_done(db, stamp=stamp))


class FailureRetryReexecutionTests(unittest.TestCase):
    def test_sync_failure_keeps_pending_and_retry_concludes_same_request(self):
        db = FakeDb(pending())
        sync, stamp = gate.decide("schedule", db)
        self.assertTrue(sync)

        def failing_sync():
            raise RuntimeError("simulated bank failure")

        with self.assertRaises(RuntimeError):
            failing_sync()
        # Workflow marks done only on success(), so nothing is marked.
        self.assertEqual(db.ref.data["status"], "pending")
        self.assertEqual(db.txn.writes, [])
        # Retry run captures the same request and concludes it.
        sync, retry_stamp = gate.decide("schedule", db)
        self.assertTrue(sync)
        self.assertEqual(retry_stamp, stamp)
        self.assertEqual(mark(db, retry_stamp), "marked")
        self.assertEqual(db.ref.data["status"], "done")

    def test_mark_done_failure_keeps_pending_and_retry_is_idempotent(self):
        db = FakeDb(pending())
        _, stamp = gate.decide("schedule", db)
        db.fail_next_txn_write = True
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            with self.assertRaises(RuntimeError):
                gate.mark_done_result(db, stamp=stamp)
        self.assertEqual(db.ref.data["status"], "pending")
        # Retry with the same stamp succeeds exactly once.
        self.assertEqual(mark(db, stamp), "marked")
        self.assertEqual(mark(db, stamp), "already_done")
        self.assertEqual(len(db.txn.writes), 1)

    def test_reexecution_after_done_does_not_rewrite(self):
        db = FakeDb(pending())
        _, stamp = gate.decide("schedule", db)
        self.assertEqual(mark(db, stamp), "marked")
        processed_at = NOW + timedelta(minutes=3)
        db.ref.data["processedAt"] = processed_at
        # Scheduled re-execution: nothing pending, no sync, no stamp.
        self.assertEqual(gate.decide("schedule", db), (False, ""))
        # Manual re-execution syncs but captures no stamp and the
        # empty-stamp mark-done leaves the done request untouched.
        sync, manual_stamp = gate.decide("workflow_dispatch", db)
        self.assertTrue(sync)
        self.assertEqual(manual_stamp, "")
        self.assertEqual(mark(db, manual_stamp), "no_stamp")
        self.assertEqual(db.ref.data["processedAt"], processed_at)
        self.assertEqual(len(db.txn.writes), 1)


class CliTests(unittest.TestCase):
    def test_mark_done_without_stamp_argument_is_refused(self):
        with patch.object(gate, "_client", side_effect=AssertionError("no client")):
            with redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    gate.main(["--mark-done"])
        self.assertEqual(ctx.exception.code, 2)

    def test_mark_done_with_empty_stamp_is_a_noop(self):
        with patch.object(gate, "_client", side_effect=AssertionError("no client")):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(
                    gate.main(["--mark-done", "--request-stamp", ""]), 0
                )
        self.assertIn("nothing marked", out.getvalue())

    def test_mark_done_with_malformed_stamp_fails_closed(self):
        with patch.object(gate, "_client", side_effect=AssertionError("no client")):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(
                    gate.main(["--mark-done", "--request-stamp", "lixo"]), 2
                )

    def test_mark_done_cli_passes_the_captured_stamp(self):
        db = FakeDb(pending())
        stamp = gate._stamp(db.ref.data)
        with patch.object(gate, "_client", return_value=db), patch.object(
            gate, "firestore", STUB_FIRESTORE
        ):
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(
                    gate.main(["--mark-done", "--request-stamp", stamp]), 0
                )
        self.assertIn("marked done", out.getvalue())
        self.assertEqual(db.ref.data["status"], "done")


class WorkflowWiringTests(unittest.TestCase):
    """The workflow must actually pass the gate stamp to mark-done.

    Regression: the gate captured request_stamp but the workflow
    called --mark-done without it, falling back to the unconditional
    path that erased requests written during the sync.
    """

    @classmethod
    def setUpClass(cls):
        workflow = (
            Path(__file__).resolve().parent
            / ".github"
            / "workflows"
            / "cora-balance.yml"
        )
        cls.text = workflow.read_text(encoding="utf-8")

    def test_mark_done_receives_the_gate_stamp_via_env(self):
        self.assertIn(
            "REQUEST_STAMP: ${{ steps.gate.outputs.request_stamp }}", self.text
        )
        self.assertIn(
            'python balance_request_gate.py --mark-done '
            '--request-stamp "$REQUEST_STAMP"',
            self.text,
        )
        # No bare --mark-done call may remain.
        for line in self.text.splitlines():
            if "--mark-done" in line:
                self.assertIn("--request-stamp", line)

    def test_stages_preserved_gate_sync_mark_in_order(self):
        gate_at = self.text.index("id: gate")
        sync_at = self.text.index("python cora_balance.py")
        mark_at = self.text.index("--mark-done")
        self.assertLess(gate_at, sync_at)
        self.assertLess(sync_at, mark_at)
        # Mark-done only after a successful sync of a gated run.
        self.assertIn(
            "if: success() && steps.gate.outputs.should_run == 'true'",
            self.text,
        )
        self.assertIn("if: steps.gate.outputs.should_run == 'true'", self.text)

    def test_no_shell_interpolation_and_queue_preserved(self):
        for line in self.text.splitlines():
            if line.strip().startswith("run:"):
                self.assertNotIn("${{", line)
        self.assertIn("group: vinas-finance-writers", self.text)
        self.assertIn("cancel-in-progress: false", self.text)
        self.assertIn("if: github.ref == 'refs/heads/main'", self.text)
        self.assertIn("cron: '*/5 * * * *'", self.text)


if __name__ == "__main__":
    unittest.main()
