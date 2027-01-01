from datetime import date
from pix404_settlement import plan_settlements, adjust_admin_totals, receipt_key

PAYER = "a" * 64
LINKS = {"404": PAYER, "204": "b" * 64}

def pix(entry="e1", day="2027-01-05", amount=25000, key=PAYER, kind="credit"):
    return {"entryId": entry, "date": day, "type": kind,
            "transactionType": "PIX", "amountCents": amount,
            "counterPartyKey": key, "description": "Pix recebido"}

def inv(i="i1", due="2027-01-01", amount=25000, status="OPEN"):
    return {"id": i, "due_date": due, "total_amount": amount, "status": status}

def test_unique_match_pending_boleto():
    plan = plan_settlements([pix()], [inv()], LINKS, {})
    assert len(plan["matches"]) == 1
    m = plan["matches"][0]
    assert m["period"] == "2027-01" and m["pixDate"] == "2027-01-05"
    assert m["receiptKey"] == receipt_key("e1")

def test_wrong_payer_or_amount_never_matches():
    plan = plan_settlements([pix(key="c" * 64), pix("e2", amount=24900)],
                            [inv()], LINKS, {})
    assert plan["matches"] == []

def test_shared_payer_blocks():
    plan = plan_settlements([pix()], [inv()], {"404": PAYER, "401": PAYER}, {})
    assert plan["matches"] == [] and plan["review"][0]["reason"] == "payer_not_unique"

def test_two_pix_same_boleto_ambiguous():
    plan = plan_settlements([pix("e1"), pix("e2", "2027-01-06")], [inv()], LINKS, {})
    assert plan["matches"] == []
    assert all(r["reason"] == "ambiguous_candidates" for r in plan["review"])

def test_same_month_boleto_has_priority_over_window():
    # Pix 2027-01-05 settles the January boleto, paid on the Pix date,
    # even with an older open boleto inside the wider window.
    plan = plan_settlements([pix()], [inv(), inv("i2", "2026-12-01", status="LATE")],
                            LINKS, {})
    assert len(plan["matches"]) == 1
    assert plan["matches"][0]["period"] == "2027-01"
    assert plan["matches"][0]["pixDate"] == "2027-01-05"

def test_two_same_month_boletos_ambiguous():
    plan = plan_settlements([pix()], [inv(), inv("i2", "2027-01-10")],
                            LINKS, {})
    assert plan["matches"] == []

def test_outside_window_no_match():
    plan = plan_settlements([pix(day="2027-03-01")], [inv()], LINKS, {})
    assert plan["matches"] == [] and plan["review"][0]["reason"] == "no_open_boleto"

def test_already_settled_idempotent():
    existing = {"2027-01": {"status": "paid", "invoiceId": "i1",
                            "receiptKey": receipt_key("e1")}}
    plan = plan_settlements([pix()], [inv(status="LATE")], LINKS, existing)
    assert plan["matches"] == [] and len(plan["already"]) == 1

def test_unallocated_period_can_be_settled():
    existing = {"2027-01": {"status": "unallocated"}}
    plan = plan_settlements([pix()], [inv()], LINKS, existing)
    assert len(plan["matches"]) == 1 and plan["matches"][0]["overwriteUnallocated"]

def test_pix_without_key_reported_not_matched():
    row = pix(); del row["counterPartyKey"]
    plan = plan_settlements([row], [inv()], LINKS, {})
    assert plan["matches"] == [] and plan["pix_without_key"] == {"2027-01": 1}

def test_reversal_debit_blocks():
    plan = plan_settlements([pix(), pix("e9", "2027-01-07", kind="debit")],
                            [inv()], LINKS, {})
    assert plan["matches"] == []
    assert plan["review"][0]["reason"] == "possible_reversal"

def test_paid_or_cancelled_boleto_not_candidate():
    plan = plan_settlements([pix()], [inv(status="PAID")], LINKS, {})
    assert plan["matches"] == []

def test_adjust_admin_totals():
    rows = [inv(status="LATE")]
    counts = {"paid": 0, "cancelled": 0, "overdue": 1, "pending": 0, "unclassified": 0}
    amounts = {"total": 25000, "paid": 0, "pending": 0, "overdue": 25000,
               "cancelled": 0, "paidNominal": 0}
    settlement = {"status": "paid", "invoiceId": "i1", "amountCents": 25000}
    counts, amounts, adjusted = adjust_admin_totals(
        rows, settlement, date(2027, 1, 10), counts, amounts)
    assert adjusted and counts["paid"] == 1 and counts["overdue"] == 0
    assert amounts["paid"] == 25000 and amounts["overdue"] == 0


def test_statement_mirror_annotates_without_rewriting_original():
    from hashlib import sha256
    from statement_sync import build_statement
    class Bank:
        def statement(self, start, end, page=1):
            return {"start": {"balance": 0}, "end": {"balance": 25000},
                    "entries": [{"id": "entry-1", "type": "CREDIT",
                                 "amount": 25000,
                                 "createdAt": "2026-12-02T12:00:00Z",
                                 "transaction": {"type": "PIX",
                                                 "description": "PIX recebido"}}]}
    key = sha256(b"entry-1").hexdigest()
    settlements = {key: {"status": "paid", "unit": "404", "period": "2026-12",
                         "amountCents": 25000, "paidDate": "2026-12-02",
                         "receiptKey": key}}
    payload = build_statement(Bank(), "2026-12-01", "2026-12-31",
                              {}, {}, {}, settlements=settlements)
    row = payload["statementEntries"][0]
    assert row["candidateUnits"] == ["404"]
    assert row["settledPeriod"] == "2026-12" and row["matchStatus"] == "matched"
    assert row["entryId"] == "entry-1" and row["amountCents"] == 25000
    assert row["description"] == "PIX recebido" and row["date"] == "2026-12-02"

RESIDENT = ["Maria Clara Souza Lima"]

def pix_name(name="MARIA CLARA SOUZA LIMA", **kw):
    row = pix(**kw); del row["counterPartyKey"]; row["payerName"] = name
    return row

def test_name_fallback_matches_full_name():
    plan = plan_settlements([pix_name()], [inv()], LINKS, {},
                            resident_names=RESIDENT)
    assert len(plan["matches"]) == 1
    assert plan["matches"][0]["matchMethod"] == "payer_name"
    assert plan["pix_without_key"] == {}

def test_name_fallback_middle_omitted_and_accents():
    plan = plan_settlements([pix_name("Maria Souza Lima")], [inv()], LINKS, {},
                            resident_names=["Maria Clara Souza Lima"])
    assert len(plan["matches"]) == 1

def test_name_fallback_wrong_or_partial_name_never():
    for name in ["Maria Clara Souza", "Maria Lima", "Joana Clara Souza Lima",
                 "Maria Clara Souza Lima Silva", ""]:
        plan = plan_settlements([pix_name(name)], [inv()], LINKS, {},
                                resident_names=RESIDENT)
        assert plan["matches"] == [], name

def test_name_fallback_blocked_when_other_unit_same_name():
    plan = plan_settlements([pix_name()], [inv()], LINKS, {},
                            resident_names=RESIDENT,
                            other_resident_names=["Maria Clara Souza Lima"])
    assert plan["matches"] == []

def test_document_key_present_wrong_never_name_fallback():
    row = pix(key="c" * 64); row["payerName"] = RESIDENT[0]
    plan = plan_settlements([row], [inv()], LINKS, {}, resident_names=RESIDENT)
    assert plan["matches"] == []

def test_name_reversal_debit_blocks():
    debit = pix_name(kind="debit", entry="e9", day="2027-01-07")
    plan = plan_settlements([pix_name(), debit], [inv()], LINKS, {},
                            resident_names=RESIDENT)
    assert plan["matches"] == []
    assert plan["review"][0]["reason"] == "possible_reversal"

def test_expected_name_matches_order_and_omission():
    # Fixture name is the owner-provided expected payer name for 404.
    for name in ["Maria Fatima Holanda Rebonato",
                 "REBONATO MARIA FATIMA HOLANDA",
                 "Maria Holanda Rebonato",
                 "M Fatima Holanda Rebonato",
                 "Maria F Holanda Rebonato"]:
        plan = plan_settlements([pix_name(name)], [inv()], LINKS, {},
                                resident_names=["Outra Pessoa Qualquer"])
        assert len(plan["matches"]) == 1, name

def test_expected_name_partial_or_extra_never():
    for name in ["Maria Fatima", "Maria Rebonato", "Fatima Holanda",
                 "Maria Fatima Holanda Silva", "Maria Fatima Rebonato Jr"]:
        plan = plan_settlements([pix_name(name)], [inv()], LINKS, {},
                                resident_names=["Outra Pessoa Qualquer"])
        assert plan["matches"] == [], name

def test_description_name_match_settles():
    row = pix(); del row["counterPartyKey"]
    row["description"] = "Pix recebido de Maria Fatima Holanda Rebonato"
    plan = plan_settlements([row], [inv()], LINKS, {},
                            resident_names=["Maria Fatima Holanda Rebonato"])
    assert len(plan["matches"]) == 1
    assert plan["matches"][0]["matchMethod"] == "description_name"

def test_description_partial_name_never_matches():
    row = pix(); del row["counterPartyKey"]
    row["description"] = "Pix recebido de Fatima Silva"
    plan = plan_settlements([row], [inv()], LINKS, {},
                            resident_names=["Maria Fatima Holanda Rebonato"])
    assert plan["matches"] == []

def test_diagnose_entries_no_names():
    from pix404_settlement import diagnose_entries
    row = pix(); del row["counterPartyKey"]
    row["payerName"] = "Maria Fatima Holanda Rebonato"
    rows = diagnose_entries([row])
    assert len(rows) == 1 and rows[0]["tokens"]["fatima"] is True
    assert "Maria" not in str(rows) and "Rebonato" not in str(rows)


def test_abbreviated_pix_name_payer_and_description():
    # Owner-confirmed abbreviated Pix forms (2026-12-31): Nov payer
    # "Maria F Holanda Rebonato", Dec "Fatima F Holanda Rebonato",
    # with or without punctuation on the initial, in payerName or in
    # the description. Partial/scattered forms still never match.
    for name in ["Maria F Holanda Rebonato", "MARIA F. HOLANDA REBONATO",
                 "Fatima F Holanda Rebonato", "FATIMA F. HOLANDA REBONATO"]:
        plan = plan_settlements([pix_name(name)], [inv()], LINKS, {},
                                resident_names=["Outra Pessoa Qualquer"])
        assert len(plan["matches"]) == 1, name
    for desc in ["Pix recebido de Maria F Holanda Rebonato",
                 "Pix recebido de MARIA F. HOLANDA REBONATO",
                 "Pix recebido de Fatima F Holanda Rebonato"]:
        row = pix(); del row["counterPartyKey"]; row["description"] = desc
        plan = plan_settlements([row], [inv()], LINKS, {},
                                resident_names=["Outra Pessoa Qualquer"])
        assert len(plan["matches"]) == 1, desc
        assert plan["matches"][0]["matchMethod"] == "description_name"
    for desc in ["Pix recebido de Maria F Holanda",
                 "Pix recebido de Maria Holanda Rebonato Silva",
                 "Maria pagou Holanda e Rebonato"]:
        row = pix(); del row["counterPartyKey"]; row["description"] = desc
        plan = plan_settlements([row], [inv()], LINKS, {},
                                resident_names=["Outra Pessoa Qualquer"])
        assert plan["matches"] == [], desc


def pix_owner_ts(entry, stamp, day):
    row = pix(entry=entry, day=day); del row["counterPartyKey"]
    row["transactionAt"] = stamp
    return row

def test_owner_confirmed_timestamps_settle_nov_dec():
    rows = [pix_owner_ts("n1", "2026-11-03T08:12:00-03:00", "2026-11-03"),
            pix_owner_ts("d1", "2026-12-01T12:45:31-03:00", "2026-12-01")]
    invs = [inv("i-nov", "2026-11-01"), inv("i-dec", "2026-12-01")]
    plan = plan_settlements(rows, invs, LINKS, {},
                            resident_names=["Outra Pessoa Qualquer"])
    assert [m["period"] for m in plan["matches"]] == ["2026-11", "2026-12"]
    assert all(m["matchMethod"] == "owner_confirmed_timestamp"
               for m in plan["matches"])

def test_owner_timestamp_wrong_minute_or_duplicate_never():
    wrong = pix_owner_ts("w1", "2026-11-03T08:13:00-03:00", "2026-11-03")
    plan = plan_settlements([wrong], [inv("i-nov", "2026-11-01")], LINKS, {})
    assert plan["matches"] == []
    dup = [pix_owner_ts("a", "2026-12-01T12:45:00-03:00", "2026-12-01"),
           pix_owner_ts("b", "2026-12-01T12:45:40-03:00", "2026-12-01")]
    plan = plan_settlements(dup, [inv("i-dec", "2026-12-01")], LINKS, {})
    assert plan["matches"] == []
    assert any(r["reason"] == "ambiguous_owner_timestamp"
               for r in plan["review"])

def test_owner_timestamp_conflicting_document_key_never():
    row = pix_owner_ts("k1", "2026-11-03T08:12:00-03:00", "2026-11-03")
    row["counterPartyKey"] = "c" * 64
    plan = plan_settlements([row], [inv("i-nov", "2026-11-01")], LINKS, {})
    assert plan["matches"] == []
