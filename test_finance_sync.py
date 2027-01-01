from datetime import date

from cora_history import summarize_amounts
from statement_sync import build_statement


def test_invoice_summary_distinguishes_received_and_nominal():
    rows = [
        {"status": "PAID", "currency": "BRL", "total_amount": 100, "total_paid": 105},
        {"status": "OPEN", "due_date": "2026-11-01", "total_amount": 200},
    ]

    amounts = summarize_amounts(rows, date(2026, 11, 28))

    assert amounts["total"] == 300
    assert amounts["paidNominal"] == 100
    assert amounts["paid"] == 105
    assert amounts["overdue"] == 200
    assert summarize_amounts([dict(rows[0], currency="USD")], date(2026, 11, 28)) is None


def test_balanced_statement_does_not_treat_duplicate_candidates_as_settled():
    class Bank:
        def statement(self, start, end, page=1):
            return {
                "start": {"balance": 0},
                "end": {"balance": 200},
                "entries": [
                    {
                        "id": entry_id,
                        "type": "CREDIT",
                        "amount": 100,
                        "createdAt": "2026-11-02T01:00:00Z",
                        "transaction": {"id": "title", "type": "PAYMENT", "description": "Simulado"},
                    }
                    for entry_id in ("entry-one", "entry-two")
                ],
            }

    invoices = {
        "title": {
            "status": "PAID", "total_paid": 100,
            "paid_at": "2026-11-02T01:00:00Z", "payer": "payer",
        }
    }
    payload = build_statement(Bank(), "2026-11-01", "2026-11-30", invoices, {}, {"payer": ["102"]})

    assert payload["reconciliation"]["status"] == "matched"
    assert payload["creditMatchCounts"] == {"ambiguous": 2}
    assert all("invoiceMatched" not in row for row in payload["statementEntries"])


def test_shared_bank_attribution_is_marked_for_review():
    from hashlib import sha256

    class Bank:
        def statement(self, start, end, page=1):
            return {
                "start": {"balance": 0}, "end": {"balance": 100},
                "entries": [{
                    "id": "demo-entry", "type": "credit", "amount": 100,
                    "createdAt": "2026-11-15T12:00:00Z",
                    "transaction": {"type": "PIX", "description": "Simulado"},
                }],
            }

    key = sha256(b"demo-entry").hexdigest()
    attributes = {key: {"kind": "shared_agreement", "amountCents": 100,
                        "date": "2026-11-15", "units": ["102", "103"]}}
    payload = build_statement(Bank(), "2026-11-01", "2026-11-30", {}, {}, {}, attributions=attributes)
    assert payload["creditMatchCounts"] == {"shared_agreement_review": 1}
    assert payload["statementEntries"][0]["candidateUnits"] == ["102", "103"]
    attributes[key]["amountCents"] = 200
    payload = build_statement(Bank(), "2026-11-01", "2026-11-30", {}, {}, {}, attributions=attributes)
    assert payload["creditMatchCounts"] == {"unmatched": 1}


def test_statement_keeps_consistent_closing_when_opening_is_missing():
    class Bank:
        def statement(self, start, end, page=1):
            payload = {
                "entries": [{
                    "id": f"entry-{page}", "type": "CREDIT", "amount": 100,
                    "createdAt": "2026-11-15T12:00:00Z",
                    "transaction": {"type": "PIX", "description": "Simulado"},
                }],
                "hasNext": page == 1,
            }
            if page == 1:
                payload["end"] = {"balance": 300}
            return payload

    payload = build_statement(Bank(), "2026-11-01", "2026-11-30", {}, {}, {})
    assert len(payload["statementEntries"]) == 2
    assert payload["reconciliation"]["closingCents"] == 300
    assert payload["reconciliation"]["status"] == "unavailable"


def test_documented_empty_cora_statement_is_accepted_only_with_confirmed_zero_movement():
    class Bank:
        def statement(self, start, end, page=1):
            return {
                "start": {"date": "", "balance": 12500},
                "end": {"date": "", "balance": 12500},
                "entries": None,
                "aggregations": None,
                "header": {"businessName": "Conta de teste", "businessDocument": "12345678000199"},
            }

    payload = build_statement(Bank(), "2026-11-01", "2026-11-30", {}, {}, {})
    assert payload["statementEntries"] == []
    assert payload["statementTotalsCents"] == {"credit": 0, "debit": 0}
    assert payload["reconciliation"]["status"] == "matched"
    assert payload["reconciliation"]["openingCents"] == 12500
    assert payload["reconciliation"]["closingCents"] == 12500


def test_cora_empty_statement_with_requested_date_boundaries_is_accepted():
    class Bank:
        def statement(self, start, end, page=1):
            return {
                "start": {"date": start, "balance": 12500},
                "end": {"date": end, "balance": 12500},
                "entries": None,
                "aggregations": None,
                "header": {"businessName": "Conta de teste", "businessDocument": "12345678000199"},
            }

    payload = build_statement(Bank(), "2026-11-01", "2026-11-30", {}, {}, {})
    assert payload["statementEntries"] == []
    assert payload["reconciliation"]["status"] == "matched"


def test_cora_empty_statement_outside_requested_period_remains_blocked():
    import pytest

    class Bank:
        def statement(self, start, end, page=1):
            return {
                "start": {"date": "2026-10-01", "balance": 12500},
                "end": {"date": "2026-10-31", "balance": 12500},
                "entries": None,
                "aggregations": None,
                "header": {"businessName": "Conta de teste", "businessDocument": "12345678000199"},
            }

    with pytest.raises(ValueError, match="Unexpected collection schema"):
        build_statement(Bank(), "2026-11-01", "2026-11-30", {}, {}, {})


def test_null_cora_entries_with_movement_or_invalid_header_remain_blocked():
    import pytest

    class Bank:
        def __init__(self, *, closing=12500, start_date="", business_name="Conta de teste"):
            self.closing = closing
            self.start_date = start_date
            self.business_name = business_name

        def statement(self, start, end, page=1):
            return {
                "start": {"date": self.start_date, "balance": 12500},
                "end": {"date": "", "balance": self.closing},
                "entries": None,
                "aggregations": None,
                "header": {"businessName": self.business_name, "businessDocument": "12345678000199"},
            }

    for bank in (Bank(closing=12600), Bank(start_date="2026-11-03"), Bank(business_name="")):
        with pytest.raises(ValueError, match="Unexpected collection schema"):
            build_statement(bank, "2026-11-01", "2026-11-30", {}, {}, {})


def test_statement_attribution_loader_never_reads_internal_finance_admin_settlements():
    from statement_sync import _load_statement_attributions

    class Snapshot:
        id = "bank-entry-hash"
        def to_dict(self):
            return {"kind": "shared_agreement", "units": ["102", "103"]}

    class Collection:
        def __init__(self, name):
            self.name = name
        def stream(self):
            assert self.name == "statement_attributions", (
                "Cora statement attribution must not read internal settlement collections"
            )
            return [Snapshot()]

    class Database:
        def collection(self, name):
            return Collection(name)

    result = _load_statement_attributions(Database())
    assert result == {"bank-entry-hash": {"kind": "shared_agreement", "units": ["102", "103"]}}


def test_internal_direct_pix_settlement_is_not_used_to_relabel_original_cora_entry():
    from hashlib import sha256

    class Bank:
        def statement(self, start, end, page=1):
            return {
                "start": {"balance": 1000}, "end": {"balance": 1100},
                "entries": [{
                    "id": "cora-entry-original", "type": "CREDIT", "amount": 100,
                    "createdAt": "2026-11-15T12:00:00Z",
                    "transaction": {"type": "PIX", "description": "PIX recebido"},
                }],
            }

    key = sha256(b"cora-entry-original").hexdigest()
    internal = {
        key: {
            "kind": "direct_pix_settlement", "units": ["404"],
            "amountCents": 100, "date": "2026-11-15",
            "status": "paid", "receiptKey": key, "invoiceId": "internal-invoice",
        }
    }
    payload = build_statement(
        Bank(), "2026-11-01", "2026-11-30", {}, {}, {}, attributions=internal
    )
    row = payload["statementEntries"][0]
    assert row["matchStatus"] == "unmatched"
    assert "candidateUnits" not in row
    assert "attributionKind" not in row


def test_cora_schema_diagnostic_is_preserved_without_financial_values():
    from statement_sync import _safe_statement_validation_reason

    reason = (
        "Unexpected collection schema: response_type=dict; "
        "fields=data:dict,requestId:str; entries_type=missing; "
        "nested=data=transactions:list"
    )
    output = _safe_statement_validation_reason(ValueError(reason))
    assert "data:dict" in output
    assert "transactions:list" in output
    assert "private-entry" not in output
    assert "987654" not in output
    assert "private-request" not in output


def test_unknown_statement_error_is_redacted():
    from statement_sync import _safe_statement_validation_reason

    output = _safe_statement_validation_reason(
        ValueError("private payer data and bank payload")
    )
    assert output == "invalid bank data"


def _empty_bank(**overrides):
    payload = {
        "start": {"date": "2027-01-01", "balance": 12500},
        "end": {"date": "2027-01-01", "balance": 12500},
        "entries": None,
        "aggregations": None,
        "header": {"businessName": "Conta de teste", "businessDocument": "12345678000199"},
    }
    payload.update(overrides)

    class Bank:
        def statement(self, start, end, page=1):
            return payload

    return Bank()


def test_cora_empty_single_day_period_is_accepted():
    payload = build_statement(_empty_bank(), "2027-01-01", "2027-01-01", {}, {}, {})
    assert payload["statementEntries"] == []
    assert payload["reconciliation"]["status"] == "matched"


def test_cora_empty_opening_balance_dated_day_before_is_accepted():
    bank = _empty_bank(start={"date": "2026-12-31", "balance": 12500})
    payload = build_statement(bank, "2027-01-01", "2027-01-01", {}, {}, {})
    assert payload["statementEntries"] == []


def test_cora_empty_datetime_boundaries_and_formatted_document_are_accepted():
    bank = _empty_bank(
        start={"date": "2027-01-01T00:00:00", "balance": 12500},
        end={"date": "2027-01-01T23:59:59", "balance": 12500},
        header={"businessName": "Conta de teste", "businessDocument": "12.345.678/0001-99"},
    )
    payload = build_statement(bank, "2027-01-01", "2027-01-01", {}, {}, {})
    assert payload["statementEntries"] == []


def test_cora_empty_rejection_reports_boolean_checks_without_values():
    import pytest

    bank = _empty_bank(end={"date": "2027-01-01", "balance": 12600})
    with pytest.raises(ValueError, match="empty_checks=") as excinfo:
        build_statement(bank, "2027-01-01", "2027-01-01", {}, {}, {})
    message = str(excinfo.value)
    assert "balances_equal_int=0" in message
    assert "12500" not in message and "12600" not in message


def test_cora_null_entries_with_nonzero_aggregations_or_wrong_types_remain_blocked():
    import pytest

    banks = (
        _empty_bank(aggregations={"creditTotal": 100, "debitTotal": 0}),
        _empty_bank(aggregations="none"),
        _empty_bank(entries={"id": "x"}),
        _empty_bank(header={"businessName": "Conta", "businessDocument": "abc"}),
        _empty_bank(start={"date": "2026-12-30", "balance": 12500}),
    )
    for bank in banks:
        with pytest.raises(ValueError, match="Unexpected collection schema"):
            build_statement(bank, "2027-01-01", "2027-01-01", {}, {}, {})


def test_cora_empty_alternative_header_keys_are_accepted():
    for header in (
        {"legalName": "Conta de teste", "taxId": "12345678000199"},
        {"name": "Conta de teste", "document": {"identity": "12345678000199"}},
        {"business_name": "Conta de teste", "business_document": "12 345 678 0001 99"},
        {"companyName": "Conta de teste", "cnpj": 12345678000199},
    ):
        payload = build_statement(
            _empty_bank(header=header), "2027-01-01", "2027-01-01", {}, {}, {}
        )
        assert payload["statementEntries"] == []


def test_cora_empty_header_rejection_diagnostic_shows_format_without_values():
    import pytest

    bank = _empty_bank(header={
        "accountHolder": "Nome Secreto da Conta",
        "accountDocument": "12.345.678/0001-99",
    })
    with pytest.raises(ValueError, match="empty_checks=") as excinfo:
        build_statement(bank, "2027-01-01", "2027-01-01", {}, {}, {})
    message = str(excinfo.value)
    assert "header_name_ok=0" in message
    assert "header_document_ok=0" in message
    assert "header_keys=accountDocument+accountHolder" in message
    assert "Nome Secreto" not in message
    assert "12345678" not in message and "0001" not in message


def test_cora_empty_missing_or_wrong_header_still_blocked():
    import pytest

    banks = (
        _empty_bank(header={}),
        _empty_bank(header={"businessName": "Conta", "businessDocument": "123"}),
        _empty_bank(header={"businessName": "Conta", "businessDocument": 123}),
        _empty_bank(header={"businessName": "   ", "businessDocument": "12345678000199"}),
        _empty_bank(header={"businessName": "Conta", "businessDocument": "12.345.678/0001-9A"}),
    )
    for bank in banks:
        with pytest.raises(ValueError, match="Unexpected collection schema"):
            build_statement(bank, "2027-01-01", "2027-01-01", {}, {}, {})
