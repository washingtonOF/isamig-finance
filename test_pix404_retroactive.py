"""Retroactive direct-Pix (unit 404) totals, projection and dry-run.

Synthetic fixtures only: no real names, documents or invoice ids.
"""
import hashlib
import json
from datetime import date, datetime, timezone

import cora_history
import pix404_settlement
from cora_history import (
    DIRECT_PIX_TOTALS_MARKER,
    direct_pix_totals_marker,
    direct_pix_totals_needs_refresh,
    scan_month_limit,
    should_refresh_month,
    summarize_amounts,
)
from finance_classification import summarize_invoices
from pix404_settlement import (
    adjust_admin_totals,
    open_internal_boletos,
    receipt_key,
)
from resident_projection_sync import description_allows_bill

TODAY = date(2026, 12, 31)
RECEIPT = receipt_key("synthetic-entry")
SETTLEMENT = {
    "schema": 1, "unit": "404", "period": "2026-06", "status": "paid",
    "invoiceId": "inv-jun", "receiptKey": RECEIPT, "amountCents": 25000,
    "paidDate": "2026-06-05",
}
ROW = {"id": "inv-jun", "status": "LATE", "due_date": "2026-06-01",
       "total_amount": 25000, "total_paid": 0}


def _totals(rows):
    return summarize_invoices(rows, TODAY), summarize_amounts(rows, TODAY)


def test_retro_month_with_unmarked_settlement_refreshes():
    # June is 6 months back from December: outside the recent-3 window,
    # inside the 12-month retroactive window, marker absent.
    assert scan_month_limit(3, False) == 12
    assert should_refresh_month(6, 3, False, True, True,
                                {"monetaryDataAvailable": True},
                                SETTLEMENT)
    # Once the marker equals the receiptKey the month is left alone.
    aggregate = {"monetaryDataAvailable": True,
                 DIRECT_PIX_TOTALS_MARKER: RECEIPT}
    assert not should_refresh_month(6, 3, False, True, True,
                                    aggregate, SETTLEMENT)
    # A different receipt (settlement replaced) triggers again.
    other = dict(SETTLEMENT, receiptKey=receipt_key("other-entry"))
    assert should_refresh_month(6, 3, False, True, True, aggregate, other)


def test_retro_window_and_recent_window_bounds():
    aggregate = {"monetaryDataAvailable": True}
    # Recent months always refresh; month 12 back (index 11) still can,
    # month 13 back (index 12) cannot be pulled in by the marker.
    assert should_refresh_month(2, 3, False, True, True, aggregate, None)
    assert should_refresh_month(11, 3, False, True, True, aggregate,
                                SETTLEMENT)
    assert not should_refresh_month(12, 3, False, True, True, aggregate,
                                    SETTLEMENT)
    # Beyond the recent window, missing progress/aggregate alone does
    # not expand a bounded run; the unbounded walk still backfills.
    assert not should_refresh_month(6, 3, False, False, False, {}, None)
    assert scan_month_limit(0, False) is None
    assert should_refresh_month(30, 0, False, False, True, aggregate, None)
    assert should_refresh_month(30, 0, False, True, True,
                                {"monetaryDataAvailable": False}, None)
    assert not should_refresh_month(30, 0, False, True, True, aggregate,
                                    SETTLEMENT)
    # An explicitly selected month is a one-month run.
    assert scan_month_limit(1, True) == 1
    assert should_refresh_month(0, 1, True, True, True, aggregate, None)


def test_needs_refresh_requires_paid_valid_receipt():
    assert direct_pix_totals_needs_refresh(SETTLEMENT, {})
    assert direct_pix_totals_needs_refresh(SETTLEMENT, None)
    assert not direct_pix_totals_needs_refresh(None, {})
    assert not direct_pix_totals_needs_refresh(
        dict(SETTLEMENT, status="unallocated"), {})
    assert not direct_pix_totals_needs_refresh(
        dict(SETTLEMENT, receiptKey="not-a-hash"), {})
    assert not direct_pix_totals_needs_refresh(
        {k: v for k, v in SETTLEMENT.items() if k != "receiptKey"}, {})


def test_adjust_and_marker_are_idempotent_without_double_count():
    # Each reprocess recomputes counts/amounts from the fresh Cora rows
    # (boleto still open at Cora) and only then adjusts, so running the
    # June refresh twice yields identical totals, never paid twice.
    results = []
    for _ in range(2):
        counts, amounts = _totals([dict(ROW)])
        counts, amounts, adjusted = adjust_admin_totals(
            [dict(ROW)], SETTLEMENT, TODAY, counts, amounts)
        marker = direct_pix_totals_marker(
            [dict(ROW)], SETTLEMENT, TODAY, adjusted)
        results.append((counts, amounts, adjusted, marker))
    assert results[0] == results[1]
    counts, amounts, adjusted, marker = results[0]
    assert adjusted and marker == RECEIPT
    assert counts["paid"] == 1 and counts["overdue"] == 0
    assert amounts["paid"] == 25000 and amounts["overdue"] == 0
    assert amounts["total"] == 25000


def test_marker_when_cora_already_paid_and_none_when_unmatched():
    paid_row = dict(ROW, status="PAID", total_paid=25000)
    counts, amounts = _totals([paid_row])
    counts, amounts, adjusted = adjust_admin_totals(
        [paid_row], SETTLEMENT, TODAY, counts, amounts)
    assert not adjusted and counts["paid"] == 1
    # Totals already reflect the payment: marker stops endless retries.
    assert direct_pix_totals_marker(
        [paid_row], SETTLEMENT, TODAY, adjusted) == RECEIPT
    # Missing/cancelled/mismatched boleto: no marker, scan keeps trying.
    for rows in ([], [dict(ROW, status="CANCELLED")],
                 [dict(ROW, total_amount=24000)]):
        assert direct_pix_totals_marker(
            rows, SETTLEMENT, TODAY, False) is None
    assert direct_pix_totals_marker(
        [dict(ROW)], None, TODAY, False) is None


def test_projection_keeps_settled_bill_without_unit_in_description():
    settlement = {"invoiceId": "inv-jun", "status": "paid"}
    # Description names no unit, settlement identifies the invoice.
    assert description_allows_bill("Taxa condominial", "404",
                                   settlement, "inv-jun")
    assert description_allows_bill("", "404", settlement, "inv-jun")
    assert description_allows_bill(None, "404", settlement, "inv-jun")
    # No settlement, or settlement for another invoice: still dropped.
    assert not description_allows_bill("Taxa condominial", "404",
                                       None, "inv-jun")
    assert not description_allows_bill("Taxa condominial", "404",
                                       settlement, "inv-jul")
    # The exception is unit 404 only.
    assert not description_allows_bill("Taxa condominial", "405",
                                       settlement, "inv-jun")
    # A description naming a different unit is a conflict: dropped
    # even when the settlement matches the invoice.
    assert not description_allows_bill("Unidade 405", "404",
                                       settlement, "inv-jun")
    assert not description_allows_bill("Unidade 404 e unidade 405", "404",
                                       settlement, "inv-jun")
    # The normal path is unchanged.
    assert description_allows_bill("Apartamento 404", "404", None, "inv-jun")
    assert not description_allows_bill("Apartamento 405", "404",
                                       None, "inv-jun")


def test_dry_open_count_excludes_internally_settled():
    invoices = [
        {"id": "inv-jun", "due_date": "2026-06-01",
         "total_amount": 25000, "status": "LATE"},
        {"id": "inv-jul", "due_date": "2026-07-01",
         "total_amount": 25000, "status": "LATE"},
        {"id": "inv-ago", "due_date": "2026-08-01",
         "total_amount": 25000, "status": "OPEN"},
        {"id": "inv-other-amount", "due_date": "2026-08-01",
         "total_amount": 24000, "status": "OPEN"},
        {"id": "inv-paid-cora", "due_date": "2026-09-01",
         "total_amount": 25000, "status": "PAID"},
    ]
    existing = {
        "2026-07": {"status": "paid", "invoiceId": "inv-jul"},
        "2026-06": {"status": "paid", "invoiceId": "inv-jun"},
        "2026-08": {"status": "unallocated"},
    }
    open_months, settled_periods = open_internal_boletos(invoices, existing)
    # Jun/Jul stay open at Cora but are settled internally.
    assert dict(open_months) == {"2026-08": 1}
    assert settled_periods == ["2026-06", "2026-07"]
    open_months, settled_periods = open_internal_boletos(invoices, {})
    assert sum(open_months.values()) == 3 and settled_periods == []


def test_dry_run_prints_settled_periods_and_internal_open(monkeypatch,
                                                           capsys):
    invoices = [
        {"id": "inv-jun", "due_date": "2026-06-01",
         "total_amount": 25000, "status": "LATE"},
        {"id": "inv-ago", "due_date": "2026-08-01",
         "total_amount": 25000, "status": "OPEN"},
    ]
    existing = {"2026-06": {"status": "paid", "invoiceId": "inv-jun",
                            "receiptKey": RECEIPT}}
    monkeypatch.setattr(
        pix404_settlement, "load_inputs",
        lambda db, today, months: ([], invoices, {"404": "a" * 64},
                                   existing, [], []))
    pix404_settlement.run(None, apply=False, today=TODAY, months=12)
    out = capsys.readouterr().out
    assert "pix404 settled_period 2026-06" in out
    assert "pix404 settled_periods_total 1" in out
    assert "pix404 open_boleto_250 2026-08 1" in out
    assert "pix404 open_boletos_250_total 1" in out
    assert RECEIPT not in out


class _Snapshot:
    def __init__(self, data):
        self._data = data

    @property
    def exists(self):
        return self._data is not None

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


class _Ref:
    def __init__(self, db, collection, doc_id):
        self.db, self.collection, self.id = db, collection, doc_id

    def __hash__(self):
        return hash((self.collection, self.id))

    def __eq__(self, other):
        return (isinstance(other, _Ref)
                and (self.collection, self.id) == (other.collection,
                                                   other.id))

    def get(self):
        return _Snapshot(self.db.store.get((self.collection, self.id)))


class _Collection:
    def __init__(self, db, name):
        self.db, self.name = db, name

    def document(self, doc_id):
        return _Ref(self.db, self.name, doc_id)


class _Batch:
    def __init__(self, db):
        self.db, self.writes = db, []

    def set(self, ref, payload, merge=False):
        self.writes.append((ref, payload, merge))

    def create(self, ref, payload):
        assert (ref.collection, ref.id) not in self.db.store
        self.writes.append((ref, payload, False))

    def commit(self):
        for ref, payload, merge in self.writes:
            key = (ref.collection, ref.id)
            if merge and key in self.db.store:
                self.db.store[key] = {**self.db.store[key], **payload}
            else:
                self.db.store[key] = dict(payload)


class _Db:
    def __init__(self):
        self.store = {}

    def collection(self, name):
        return _Collection(self, name)

    def batch(self):
        return _Batch(self)


def test_history_run_reprocesses_june_once_and_marks_totals(monkeypatch):
    periods = [f"2026-{month:02d}" for month in range(1, 13)]
    rows_by_period = {}
    for period in periods:
        row = {"id": f"inv-{period}", "status": "LATE",
               "due_date": f"{period}-01", "total_amount": 10000,
               "total_paid": 0, "currency": "BRL"}
        rows_by_period[period] = [row]
    rows_by_period["2026-06"] = [dict(ROW, currency="BRL")]

    db = _Db()
    for period in periods:
        db.store[("cora_history_progress", period)] = {"count": 1}
        db.store[("finance_admin", period)] = {
            "monetaryDataAvailable": True,
            "invoiceCounts": {"paid": 0, "overdue": 1, "total": 1},
            "invoiceAmountsCents": {"paid": 0, "overdue": 25000,
                                    "total": 25000},
        }
        for row in rows_by_period[period]:
            key = hashlib.sha256(row["id"].encode()).hexdigest()
            db.store[("cora_invoice_private", key)] = {
                "payer": "p" * 64,
                "boletoUrl": "https://cora.com.br/boleto",
                "boletoExpiresAt": None,
                "boletoCheckedAt": datetime(2026, 12, 31,
                                            tzinfo=timezone.utc),
            }
    db.store[("finance_admin", "direct_pix_404_2026-06")] = dict(SETTLEMENT)

    calls = []

    class FakeClient:
        def invoices(self, start, end, page=1):
            calls.append(start[:7])
            return {"items": [dict(r) for r in rows_by_period[start[:7]]],
                    "hasNext": False}

        def invoice_details(self, invoice_id):
            raise AssertionError("detail fetch must not be needed")

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 31, 12, tzinfo=tz or timezone.utc)

    monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT", json.dumps(
        {"project_id": "vinnas-del-mar-finance"}))
    monkeypatch.setenv("CORA_RECENT_MONTHS", "3")
    monkeypatch.delenv("CORA_BILL_MONTH", raising=False)
    monkeypatch.delenv("CORA_CURRENT_ONLY", raising=False)
    monkeypatch.setattr(cora_history, "datetime", FixedDatetime)
    monkeypatch.setattr(cora_history.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(cora_history.firestore, "Client",
                        lambda **kwargs: db)
    monkeypatch.setattr(
        cora_history.service_account.Credentials,
        "from_service_account_info", lambda info: object())
    monkeypatch.setattr(cora_history, "CoraClient", FakeClient)

    cora_history.main()
    # Recent three plus June, pulled in by the missing totals marker.
    assert calls == ["2026-12", "2026-11", "2026-10", "2026-06"]
    june = db.store[("finance_admin", "2026-06")]
    assert june[DIRECT_PIX_TOTALS_MARKER] == RECEIPT
    assert june["invoiceCounts"]["paid"] == 1
    assert june["invoiceCounts"]["overdue"] == 0
    assert june["invoiceAmountsCents"]["paid"] == 25000
    assert june["invoiceAmountsCents"]["overdue"] == 0
    # The marker is admin-only.
    assert DIRECT_PIX_TOTALS_MARKER not in db.store[
        ("finance_public", "2026-06")]

    calls.clear()
    cora_history.main()
    # Marker matches now: June is not reprocessed, totals unchanged.
    assert calls == ["2026-12", "2026-11", "2026-10"]
    june = db.store[("finance_admin", "2026-06")]
    assert june["invoiceCounts"]["paid"] == 1
    assert june["invoiceAmountsCents"]["paid"] == 25000
