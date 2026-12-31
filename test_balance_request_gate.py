"""Gate must not clobber a refresh request written during a sync."""
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import balance_request_gate as gate


class FakeRef:
    def __init__(self, data):
        self.data = data
        self.writes = []

    def get(self, transaction=None):
        return SimpleNamespace(to_dict=lambda: dict(self.data))

    def set(self, payload, merge=False):
        self.writes.append((payload, merge))


class FakeTxn:
    def __init__(self):
        self.writes = []

    def set(self, ref, payload, merge=False):
        self.writes.append((ref, payload, merge))


class FakeDb:
    def __init__(self, data):
        self.ref = FakeRef(data)
        self.txn = FakeTxn()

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


class DecideTests(unittest.TestCase):
    def test_schedule_pending_recent_syncs_with_stamp(self):
        db = FakeDb(pending())
        sync, stamp = gate.decide("schedule", db)
        self.assertTrue(sync)
        self.assertEqual(stamp, gate._stamp(db.ref.data))

    def test_schedule_stale_or_done_does_not_sync(self):
        self.assertFalse(gate.decide("schedule", FakeDb(pending(60 * 25)))[0])
        self.assertFalse(
            gate.decide("schedule", FakeDb({"status": "done", "requestedAt": NOW}))[0]
        )

    def test_dispatch_syncs_and_captures_pending_stamp(self):
        db = FakeDb(pending())
        sync, stamp = gate.decide("workflow_dispatch", db)
        self.assertTrue(sync)
        self.assertEqual(stamp, gate._stamp(db.ref.data))

    def test_unknown_event_never_syncs(self):
        self.assertEqual(gate.decide("pull_request", FakeDb(pending())), (False, ""))


class MarkDoneTests(unittest.TestCase):
    def test_marks_only_the_captured_request(self):
        db = FakeDb(pending())
        stamp = gate._stamp(db.ref.data)
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            self.assertTrue(gate.mark_done(db, stamp=stamp))
        self.assertEqual(len(db.txn.writes), 1)
        self.assertEqual(db.txn.writes[0][1]["status"], "done")

    def test_newer_request_is_preserved(self):
        captured = gate._stamp(pending(age_minutes=30))
        db = FakeDb(pending(age_minutes=1))  # written during the sync
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            self.assertFalse(gate.mark_done(db, stamp=captured))
        self.assertEqual(db.txn.writes, [])

    def test_empty_stamp_marks_nothing(self):
        db = FakeDb(pending())
        with patch.object(gate, "firestore", STUB_FIRESTORE):
            self.assertFalse(gate.mark_done(db, stamp=""))
        self.assertEqual(db.txn.writes, [])
        self.assertEqual(db.ref.writes, [])


if __name__ == "__main__":
    unittest.main()
