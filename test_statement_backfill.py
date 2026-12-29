from datetime import date

import pytest

from statement_backfill import merge_entries, period_list, run_backfill


def row(entry_id, amount=100, **extra):
    base = {"entryId": entry_id, "date": "2024-01-10",
            "transactionAt": "2024-01-10T12:00:00-03:00", "type": "credit",
            "transactionType": "PIX", "description": "Simulado",
            "amountCents": amount, "matchStatus": "unmatched"}
    base.update(extra)
    return base


def test_period_list_covers_history_plus_december_2026():
    periods = period_list()
    assert periods[0] == "2023-04"
    assert periods[-2] == "2025-11"
    assert periods[-1] == "2026-12"
    assert len(periods) == 33
    assert "2025-12" not in periods and "2026-11" not in periods
    with pytest.raises(ValueError):
        period_list("2023-03", "2025-11", "")
    with pytest.raises(ValueError):
        period_list("2023-04", "2027-01", "")


def test_merge_unions_and_preserves_existing_annotations():
    existing = [row("a", settledUnit="404", matchStatus="matched"),
                row("old-only")]
    cora = [row("a"), row("b")]
    rows, counts = merge_entries(existing, cora)
    assert [r["entryId"] for r in rows] == ["a", "b", "old-only"]
    assert rows[0]["settledUnit"] == "404"
    assert rows[0]["matchStatus"] == "matched"
    assert counts == {"existing": 2, "cora": 2, "new": 1, "already": 1,
                      "existingOnly": 1, "conflicts": 0, "totalAfter": 3}
    # Idempotent: merging the result with the same Cora set adds nothing.
    rows2, counts2 = merge_entries(rows, cora)
    assert counts2["new"] == 0 and rows2 == rows


def test_merge_counts_core_conflict_without_overwriting():
    rows, counts = merge_entries([row("a", amount=100)],
                                 [row("a", amount=200)])
    assert counts["conflicts"] == 1
    assert rows[0]["amountCents"] == 100


class FakeDoc:
    def __init__(self, data):
        self._data = data

    def to_dict(self):
        return self._data


class FakeRef:
    def __init__(self, db, period):
        self.db, self.period = db, period

    def get(self):
        return FakeDoc(self.db.docs.get(self.period))


class FakeCollection:
    def __init__(self, db):
        self.db = db

    def document(self, period):
        return FakeRef(self.db, period)


class FakeBatch:
    def __init__(self, db):
        self.db, self.writes = db, []

    def set(self, ref, payload, merge=False):
        assert merge is True
        self.writes.append((ref.period, payload))

    def commit(self):
        self.db.committed = self.writes


class FakeDb:
    def __init__(self, docs):
        self.docs, self.committed = docs, None

    def collection(self, _name):
        return FakeCollection(self)

    def batch(self):
        return FakeBatch(self)


def builder(payloads):
    def build(period, start, end):
        assert start == period + "-01"
        return payloads[period]
    return build


def test_dry_run_writes_nothing_and_apply_is_idempotent():
    docs = {"2024-01": {"statementEntries": [row("a")],
                        "statementCoverageStart": "2024-01-01",
                        "statementCoverageEnd": "2024-01-31"}}
    payloads = {"2024-01": {"statementEntries": [row("a"), row("b")],
                            "reconciliation": {"status": "matched"}}}
    db = FakeDb(docs)
    summary = run_backfill(db, ["2024-01"], "dry-run",
                           date(2026, 12, 29), builder(payloads))
    assert summary["new"] == 1 and db.committed is None

    summary = run_backfill(db, ["2024-01"], "apply",
                           date(2026, 12, 29), builder(payloads))
    assert summary["new"] == 1
    period, payload = db.committed[0]
    assert period == "2024-01"
    assert [r["entryId"] for r in payload["statementEntries"]] == ["a", "b"]
    assert payload["statementTotalsCents"] == {"credit": 200, "debit": 0}

    docs["2024-01"] = payload
    summary = run_backfill(db, ["2024-01"], "apply",
                           date(2026, 12, 29), builder(payloads))
    assert summary["new"] == 0


def test_conflict_aborts_before_any_write():
    docs = {"2024-01": {"statementEntries": [row("a", amount=100)]}}
    payloads = {"2024-01": {"statementEntries": [row("a", amount=200)]}}
    db = FakeDb(docs)
    with pytest.raises(ValueError):
        run_backfill(db, ["2024-01"], "apply",
                     date(2026, 12, 29), builder(payloads))
    assert db.committed is None
