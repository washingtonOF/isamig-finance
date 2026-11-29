from resident_statement_mirror import project_statement


def test_statement_mirror_keeps_totals_and_discards_private_fields():
    source = {
        "statementSchema": 2,
        "statementCoverageStart": "2026-11-01",
        "statementCoverageEnd": "2026-11-28",
        "statementEntries": [
            {"date": "2026-11-04", "type": "credit", "amountCents": 12, "payerName": "Simulado"},
            {"date": "2026-11-04", "type": "credit", "amountCents": 8, "entryId": "p1"},
            {"date": "2026-11-04", "type": "debit", "amountCents": 5, "description": "Privado"},
        ],
        "statementTotalsCents": {"credit": 20, "debit": 5},
    }
    assert project_statement("2026-11", source)["days"] == [
        {"date": "2026-11-04", "credit": 20, "debit": 5},
    ]
