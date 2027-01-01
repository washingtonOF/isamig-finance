"""Internal direct-Pix settlement for unit 404 (owner-authorized rule).

Rule: a Pix credit of exactly R$ 250.00 whose counterparty document key
(counterPartyKey, HMAC) equals the payer linked to unit 404 -- or, when
Cora omits the document on Pix credits (observed in production), whose
payer name matches the full name on the 404 resident record -- settles, inside
the portal only, the single open boleto of that payer with the same total
amount due within the window around the Pix date. Nothing is written back
to Cora (read-only integration). Ambiguity never settles: it is reported
for manual review. Logs show only periods, dates and counts -- never names,
documents or invoice ids.
"""
import hashlib
import os
import json
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

UNIT = "404"
AMOUNT_CENTS = 25000
WINDOW_BEFORE_DAYS = 45
WINDOW_AFTER_DAYS = 15
OPEN_STATUSES = {"OPEN", "PENDING", "LATE", "OVERDUE"}
REVERSAL_WORDS = ("md06", "estorno", "devolucao", "refund", "reversal")
# Owner-confirmed Pix instants for unit 404 (America/Fortaleza), provided
# 2026-12-31 after the synced statement carried no usable payer identity
# for these two credits: 2026-11-03 08:12 and 2026-12-01 12:45, both
# R$ 250.00. Exact minute + amount + uniqueness is the identification;
# a different minute, a duplicate at the same minute, or a conflicting
# document key never settles through this path.
OWNER_CONFIRMED_PIX_MINUTES = {"2026-11-03T08:12", "2026-12-01T12:45"}
FORTALEZA = timezone(timedelta(hours=-3))


def _norm(text):
    # Bank Pix names abbreviate middle names and punctuate initials
    # ("Maria F. Holanda Rebonato", "Fatima F. Holanda Rebonato").
    # Treat punctuation as a separator so an initial stays an initial
    # instead of becoming an unknown token that blocks the match.
    cleaned = "".join(
        c if c.isalnum() else " "
        for c in unicodedata.normalize("NFD", str(text).casefold())
        if not unicodedata.combining(c))
    return " ".join(cleaned.split())


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _pix_minute(row):
    """Fortaleza minute key (YYYY-MM-DDTHH:MM) from transactionAt."""
    raw = row.get("transactionAt")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        stamp = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is not None:
        stamp = stamp.astimezone(FORTALEZA)
    return stamp.strftime("%Y-%m-%dT%H:%M")


def receipt_key(entry_id):
    return hashlib.sha256(str(entry_id).encode()).hexdigest()


def _name_tokens(text):
    return [t for t in _norm(text).split() if len(t) > 1]


# Expected payer name for unit 404, owner-provided 2026-12-28, stored only
# as SHA-256 token hashes so the full name never appears in code or logs.
EXPECTED_NAME_TOKEN_HASHES = {
    "94aec9fbed989ece189a7e172c9cf41669050495152bc4c1dbf2a38d7fd85627",
    "10c932ece8048a7386160bf1463a4db09c26613801369bd5d1d00a7ed6c001dd",
    "476657c3c8c68ce691d51a29f6761d4f6d82a883f0c6bf82c3345bd58648ca15",
    "3f2ca86008c2ba00e525a7f08745ffc7996e1c858cbd7d16fe3bb5869c07b9b9",
}
EXPECTED_NAME_INITIAL_HASHES = {
    hashlib.sha256(c.encode()).hexdigest() for c in "mfhr"}


def _expected_name_matches(payer_name):
    """Order-free match against the expected name: >=3 full tokens from
    the expected set (middle names may be omitted/reordered), or >=2 full
    tokens plus initials for the rest. Extra unknown tokens never match."""
    raw = _norm(payer_name).split()
    full = [t for t in raw if len(t) > 1]
    initials = [t for t in raw if len(t) == 1]
    hashes = {hashlib.sha256(t.encode()).hexdigest() for t in full}
    if not hashes <= EXPECTED_NAME_TOKEN_HASHES:
        return False
    if len(hashes) >= 3 and not initials:
        return True
    if len(hashes) >= 2 and initials and all(
            hashlib.sha256(c.encode()).hexdigest()
            in EXPECTED_NAME_INITIAL_HASHES for c in initials):
        return len(hashes) + len(initials) >= 3
    return False


def name_matches(payer_name, resident_names):
    """Full-token name match: first+last equal, one token set containing
    the other (middle names may be omitted by the bank), >=2 tokens."""
    if _expected_name_matches(payer_name):
        return True
    payer = _name_tokens(payer_name)
    if len(payer) < 2:
        return False
    # First+last alone is too weak when the resident name is longer:
    # require at least three full tokens (bank may omit middle names).
    if len(payer) == 2 and any(len(_name_tokens(n)) > 2
                               for n in resident_names or []):
        return False
    for name in resident_names or []:
        resident = _name_tokens(name)
        if len(resident) < 2:
            continue
        if payer[0] != resident[0] or payer[-1] != resident[-1]:
            continue
        if set(payer) <= set(resident) or set(resident) <= set(payer):
            return True
    return False


DIAG_TOKEN_HASHES = {
    "fatima": "10c932ece8048a7386160bf1463a4db09c26613801369bd5d1d00a7ed6c001dd",
    "holanda": "476657c3c8c68ce691d51a29f6761d4f6d82a883f0c6bf82c3345bd58648ca15",
    "rebonato": "3f2ca86008c2ba00e525a7f08745ffc7996e1c858cbd7d16fe3bb5869c07b9b9",
}


def description_name_matches(description):
    """Unambiguous name-in-description match: the Pix description must
    carry fatima + rebonato + at least one more expected token, or the
    exact abbreviated sequence Maria/Fatima F Holanda Rebonato. Extra
    words are expected in bank descriptions, so containment (not subset)
    is used, but three specific tokens together cannot be a coincidence.
    """
    tokens = _norm(description).split()
    hashes = {hashlib.sha256(t.encode()).hexdigest()
              for t in tokens if len(t) > 1}
    present = hashes & EXPECTED_NAME_TOKEN_HASHES
    if (DIAG_TOKEN_HASHES["fatima"] in present
            and DIAG_TOKEN_HASHES["rebonato"] in present
            and len(present) >= 3):
        return True
    # Abbreviated Pix form in the description, e.g. "Maria F Holanda
    # Rebonato" (owner-confirmed 2026-12-31): require the exact
    # contiguous sequence, hashed token by token, so a partial name
    # or scattered words never match.
    token_hashes = [hashlib.sha256(t.encode()).hexdigest() for t in tokens]
    maria = next(iter(EXPECTED_NAME_TOKEN_HASHES - set(
        DIAG_TOKEN_HASHES.values())))
    initial_f = hashlib.sha256(b"f").hexdigest()
    sequences = (
        [maria, initial_f, DIAG_TOKEN_HASHES["holanda"],
         DIAG_TOKEN_HASHES["rebonato"]],
        [DIAG_TOKEN_HASHES["fatima"], initial_f,
         DIAG_TOKEN_HASHES["holanda"], DIAG_TOKEN_HASHES["rebonato"]],
    )
    return any(token_hashes[i:i + 4] == list(seq)
               for seq in sequences
               for i in range(len(token_hashes) - 3))


def plan_settlements(entries, invoices, links, existing, *, today=None,
                     resident_names=None, other_resident_names=None):
    """Pure planner. Returns dict with matches/review/already/no_key counts.

    entries: statement rows (statementEntries shape).
    invoices: cora_invoice_private rows for the 404 payer.
    links: unit -> payer key for every unit.
    existing: period -> direct_pix_404_{period} document (may be {}).
    """
    payer = links.get(UNIT)
    result = {"matches": [], "review": [], "already": [],
              "pix_without_key": Counter(), "payer_unique": False}
    if not isinstance(payer, str) or len(payer) != 64:
        result["review"].append({"period": None, "reason": "invalid_payer_link"})
        return result
    if [u for u, p in links.items() if p == payer] != [UNIT]:
        result["review"].append({"period": None, "reason": "payer_not_unique"})
        return result
    result["payer_unique"] = True
    # Name fallback is only safe if no other unit carries the same name.
    name_fallback_ok = not any(
        name_matches(name, resident_names)
        for name in (other_resident_names or []))

    settled_invoices = {}
    settled_receipts = {}
    for period, doc in (existing or {}).items():
        if doc and doc.get("status") == "paid":
            if isinstance(doc.get("invoiceId"), str):
                settled_invoices[doc["invoiceId"]] = period
            if isinstance(doc.get("receiptKey"), str):
                settled_receipts[doc["receiptKey"]] = period

    confirmed_counts = Counter(
        _pix_minute(row) for row in entries
        if str(row.get("transactionType", "")).upper() == "PIX"
        and row.get("type") == "credit"
        and row.get("amountCents") == AMOUNT_CENTS
        and row.get("entryId")
        and _pix_minute(row) in OWNER_CONFIRMED_PIX_MINUTES
        and not any(w in _norm(row.get("description", ""))
                    for w in REVERSAL_WORDS))
    pix_rows, reversal_days = [], []
    for row in entries:
        if row.get("transactionType", "").upper() != "PIX":
            continue
        if row.get("amountCents") != AMOUNT_CENTS:
            continue
        day = _day(row.get("date"))
        if day is None:
            continue
        if row.get("type") == "debit" and (
                row.get("counterPartyKey") == payer
                or (not row.get("counterPartyKey") and name_fallback_ok
                    and (name_matches(row.get("payerName")
                                      or row.get("counterPartyName"),
                                      resident_names)
                         or description_name_matches(
                             row.get("description", ""))))):
            reversal_days.append(day)
            continue
        if row.get("type") != "credit":
            continue
        if any(w in _norm(row.get("description", "")) for w in REVERSAL_WORDS):
            continue
        if not row.get("entryId"):
            continue
        if row.get("counterPartyKey"):
            if row["counterPartyKey"] != payer:
                continue
            method = "document_key"
        elif (_pix_minute(row) in OWNER_CONFIRMED_PIX_MINUTES
              and confirmed_counts[_pix_minute(row)] == 1):
            method = "owner_confirmed_timestamp"
        elif _pix_minute(row) in OWNER_CONFIRMED_PIX_MINUTES:
            result["review"].append({
                "period": day.strftime("%Y-%m"),
                "pixDate": day.isoformat(),
                "reason": "ambiguous_owner_timestamp"})
            continue
        elif name_fallback_ok and name_matches(
                row.get("payerName") or row.get("counterPartyName"),
                resident_names):
            method = "payer_name"
        elif name_fallback_ok and description_name_matches(
                row.get("description", "")):
            method = "description_name"
        else:
            result["pix_without_key"][day.strftime("%Y-%m")] += 1
            continue
        pix_rows.append((day, row, method))
    pix_rows.sort(key=lambda item: item[0])

    open_invoices = []
    for inv in invoices:
        if inv.get("total_amount") != AMOUNT_CENTS:
            continue
        if str(inv.get("status", "")).upper() not in OPEN_STATUSES:
            continue
        due = _day(inv.get("due_date"))
        if due is None or not isinstance(inv.get("id"), str):
            continue
        open_invoices.append((due, inv))

    # Candidate bipartite graph Pix <-> open boleto.
    pix_candidates, invoice_candidates = {}, defaultdict(list)
    for day, row, method in pix_rows:
        key = receipt_key(row["entryId"])
        if key in settled_receipts:
            result["already"].append(
                {"period": settled_receipts[key], "pixDate": day.isoformat()})
            continue
        window = [inv for due, inv in open_invoices
                  if inv["id"] not in settled_invoices
                  and day - timedelta(days=WINDOW_BEFORE_DAYS) <= due
                  <= day + timedelta(days=WINDOW_AFTER_DAYS)]
        # Owner rule: the boleto of the Pix month is settled, paid on the
        # Pix date. Same-month candidates take priority over the wider
        # window; the window is only a fallback when that month has none.
        same_month = [inv for inv in window
                      if str(inv["due_date"])[:7] == day.strftime("%Y-%m")]
        cands = same_month or window
        pix_candidates[key] = (day, row, cands, method)
        for inv in cands:
            invoice_candidates[inv["id"]].append(key)

    for key, (day, row, cands, method) in sorted(pix_candidates.items(),
                                         key=lambda kv: kv[1][0]):
        period_hint = day.strftime("%Y-%m")
        if any(d >= day for d in reversal_days):
            result["review"].append({"period": period_hint,
                                     "pixDate": day.isoformat(),
                                     "reason": "possible_reversal"})
            continue
        if not cands:
            result["review"].append({"period": period_hint,
                                     "pixDate": day.isoformat(),
                                     "reason": "no_open_boleto"})
            continue
        if len(cands) != 1 or len(invoice_candidates[cands[0]["id"]]) != 1:
            result["review"].append({"period": period_hint,
                                     "pixDate": day.isoformat(),
                                     "reason": "ambiguous_candidates",
                                     "candidates": len(cands)})
            continue
        inv = cands[0]
        period = str(inv["due_date"])[:7]
        prior = (existing or {}).get(period) or {}
        if prior.get("status") == "paid":
            result["review"].append({"period": period,
                                     "pixDate": day.isoformat(),
                                     "reason": "period_already_settled"})
            continue
        result["matches"].append({
            "period": period,
            "pixDate": day.isoformat(),
            "dueDate": str(inv["due_date"])[:10],
            "invoiceId": inv["id"],
            "receiptKey": key,
            "amountCents": AMOUNT_CENTS,
            "matchMethod": method,
            "overwriteUnallocated": prior.get("status") == "unallocated",
        })
    result["pix_without_key"] = dict(sorted(result["pix_without_key"].items()))
    return result


# Diagnostic only (read-only): which fields do Pix credits actually carry?
# Log lines show period/date/amount/type, field presence, lengths, token
# counts and yes/no per expected token -- never a name or document.

def _field_diag(value):
    text = value if isinstance(value, str) else ""
    return (1 if text.strip() else 0, len(text), len(_norm(text).split()))


def diagnose_entries(entries):
    rows = []
    for row in entries or []:
        if str(row.get("transactionType", "")).upper() != "PIX":
            continue
        if row.get("type") != "credit":
            continue
        day = _day(row.get("date"))
        name_text = " ".join(str(row.get(k) or "") for k in
                             ("payerName", "counterPartyName"))
        hashes = {hashlib.sha256(t.encode()).hexdigest()
                  for t in _norm(name_text).split()}
        desc_hashes = {hashlib.sha256(t.encode()).hexdigest()
                       for t in _norm(row.get("description", "")).split()}
        rows.append({
            "period": day.strftime("%Y-%m") if day else None,
            "date": day.isoformat() if day else str(row.get("date"))[:10],
            "amountCents": row.get("amountCents"),
            "type": row.get("type"),
            "transactionType": row.get("transactionType"),
            "hasEntryId": bool(row.get("entryId")),
            "hasCounterPartyKey": bool(row.get("counterPartyKey")),
            "payerName": _field_diag(row.get("payerName")),
            "counterPartyName": _field_diag(row.get("counterPartyName")),
            "description": _field_diag(row.get("description")),
            "tokens": {label: h in hashes
                       for label, h in DIAG_TOKEN_HASHES.items()},
            "descTokens": {label: h in desc_hashes
                           for label, h in DIAG_TOKEN_HASHES.items()},
            "matchStatus": row.get("matchStatus"),
        })
    rows.sort(key=lambda r: (r["date"] or "", r["amountCents"] or 0))
    return rows


def run_diagnose(db, *, today=None, months=12):
    today = today or date.today()
    entries, *_ = load_inputs(db, today, months)
    rows = diagnose_entries(entries)
    by_amount = Counter(r["amountCents"] for r in rows)
    for amount in sorted(by_amount, key=lambda a: (a is None, a)):
        print("pix404diag count_by_amount_cents", amount, by_amount[amount])
    for r in rows:
        print("pix404diag", r["period"], r["date"],
              "amountCents", r["amountCents"], "type", r["type"],
              "txType", r["transactionType"],
              "entryId", int(r["hasEntryId"]),
              "counterPartyKey", int(r["hasCounterPartyKey"]),
              "payerName present/len/tokens", *r["payerName"],
              "counterPartyName present/len/tokens", *r["counterPartyName"],
              "description present/len/tokens", *r["description"],
              "nameTokens", " ".join(
                  f"{k}={'sim' if v else 'nao'}"
                  for k, v in r["tokens"].items()),
              "descTokens", " ".join(
                  f"{k}={'sim' if v else 'nao'}"
                  for k, v in r["descTokens"].items()),
              "matchStatus", r["matchStatus"])
    print("pix404diag counts pix_credits", len(rows),
          "with_payerName", sum(r["payerName"][0] for r in rows),
          "with_counterPartyName",
          sum(r["counterPartyName"][0] for r in rows),
          "with_counterPartyKey",
          sum(r["hasCounterPartyKey"] for r in rows),
          "amount_25000", by_amount.get(AMOUNT_CENTS, 0),
          "mode diagnose")
    return rows


def periods_back(today, months=12):
    periods = []
    year, month = today.year, today.month
    for _ in range(months):
        periods.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return periods


def load_inputs(db, today, months=12):
    links = {}
    for snap in db.collection("unit_payer_links").stream():
        doc = snap.to_dict() or {}
        payer = doc.get("payer") or doc.get("payerKey") or doc.get("payerId")
        if payer:
            links[snap.id] = payer
    payer = links.get(UNIT)
    invoices = []
    if payer:
        invoices = [s.to_dict() for s in
                    db.collection("cora_invoice_private")
                    .where("payer", "==", payer).stream()]
    entries, existing = [], {}
    for period in periods_back(today, months):
        doc = db.collection("finance_admin").document(period).get().to_dict() or {}
        entries.extend(doc.get("statementEntries") or [])
        settlement = (db.collection("finance_admin")
                      .document(f"direct_pix_{UNIT}_{period}").get().to_dict())
        if settlement:
            existing[period] = settlement
    resident_names, other_names = [], []
    for snap in db.collection("residents").stream():
        doc = snap.to_dict() or {}
        names = [doc.get("responsible"), doc.get("owner")]
        names = [n for n in names if isinstance(n, str) and n.strip()]
        if snap.id == UNIT:
            resident_names = names
        else:
            other_names.extend(names)
    return entries, invoices, links, existing, resident_names, other_names


def open_internal_boletos(invoices, existing):
    """Open R$ 250 boletos inside the portal, plus settled periods.

    Cora keeps internally settled boletos open (read-only integration),
    so counting raw Cora-open invoices overstates what is still owed:
    invoices already settled by a paid direct_pix_404 document are
    excluded. Returns (Counter period -> open count, sorted settled
    periods). Periods/dates/counts only -- never names or documents.
    """
    settled_invoice_ids = set()
    settled_periods = []
    for period, doc in (existing or {}).items():
        if doc and doc.get("status") == "paid":
            settled_periods.append(period)
            if isinstance(doc.get("invoiceId"), str):
                settled_invoice_ids.add(doc["invoiceId"])
    open_months = Counter(
        str(inv.get("due_date"))[:7] for inv in invoices
        if inv.get("total_amount") == AMOUNT_CENTS
        and str(inv.get("status", "")).upper() in OPEN_STATUSES
        and inv.get("id") not in settled_invoice_ids)
    return open_months, sorted(settled_periods)


def run(db, *, apply=False, today=None, months=12):
    from google.cloud import firestore
    today = today or date.today()
    (entries, invoices, links, existing,
     resident_names, other_names) = load_inputs(db, today, months)
    plan = plan_settlements(entries, invoices, links, existing, today=today,
                            resident_names=resident_names,
                            other_resident_names=other_names)
    for match in plan["matches"]:
        print("pix404", "would_write" if not apply else "writing",
              match["period"], "pix", match["pixDate"], "due", match["dueDate"],
              "via", match.get("matchMethod", "document_key"))
    for item in plan["already"]:
        print("pix404 already_settled", item["period"], "pix", item["pixDate"])
    for item in plan["review"]:
        print("pix404 review", item.get("period"), item.get("pixDate", ""),
              item["reason"])
    for period, count in plan["pix_without_key"].items():
        print("pix404 pix_without_counterparty_key", period, count)
    print("pix404 counts matches", len(plan["matches"]),
          "already", len(plan["already"]), "review", len(plan["review"]),
          "mode", "apply" if apply else "dry-run")
    if not apply:
        # Read-only evidence for the owner before any settlement: which
        # fields the 2026 Pix credits carry and which 404 boletos of
        # R$ 250 are still open, month by month. No names/documents.
        for row in diagnose_entries(entries):
            if row["amountCents"] == AMOUNT_CENTS:
                print("pix404diag", row["period"], row["date"],
                      "entryId", int(row["hasEntryId"]),
                      "counterPartyKey", int(row["hasCounterPartyKey"]),
                      "payerName present/len/tokens", *row["payerName"],
                      "counterPartyName present/len/tokens",
                      *row["counterPartyName"],
                      "description present/len/tokens", *row["description"],
                      "nameTokens", " ".join(
                          f"{k}={'sim' if v else 'nao'}"
                          for k, v in row["tokens"].items()),
                      "descTokens", " ".join(
                          f"{k}={'sim' if v else 'nao'}"
                          for k, v in row["descTokens"].items()),
                      "matchStatus", row["matchStatus"])
        # Internal open count: settled boletos stay open at Cora, so
        # exclude them here and list the settled periods instead.
        open_months, settled_periods = open_internal_boletos(
            invoices, existing)
        for period in settled_periods:
            print("pix404 settled_period", period)
        print("pix404 settled_periods_total", len(settled_periods))
        for period in sorted(open_months):
            print("pix404 open_boleto_250", period, open_months[period])
        print("pix404 open_boletos_250_total", sum(open_months.values()))
        return plan
    for match in plan["matches"]:
        ref = db.collection("finance_admin").document(
            f"direct_pix_{UNIT}_{match['period']}")
        payload = {
            "schema": 1, "unit": UNIT, "period": match["period"],
            "amountCents": match["amountCents"], "paidDate": match["pixDate"],
            "source": "cora_direct_pix", "status": "paid",
            "invoiceId": match["invoiceId"], "receiptKey": match["receiptKey"],
            "updatedAt": firestore.SERVER_TIMESTAMP,
        }

        @firestore.transactional
        def write(tx, ref=ref, payload=payload, match=match):
            old = ref.get(transaction=tx).to_dict()
            if old and old.get("status") == "paid":
                if (old.get("receiptKey") == payload["receiptKey"]
                        and old.get("invoiceId") == payload["invoiceId"]):
                    return
                raise ValueError("Conflicting settlement for " + match["period"])
            if old and old.get("status") not in (None, "unallocated"):
                raise ValueError("Unexpected settlement state for " + match["period"])
            tx.set(ref, payload)

        write(db.transaction())
        print("pix404 written", match["period"])
    return plan


def adjust_admin_totals(rows, settlement, today, counts, amounts):
    """Reflect an internal Pix settlement in admin counts/amounts.

    Only when the settled invoice is among rows and still open at Cora.
    Returns (counts, amounts, adjusted_bool); inputs are copied.
    """
    from finance_classification import classify_invoice
    counts, amounts = dict(counts), dict(amounts) if amounts else amounts
    if not settlement or settlement.get("status") != "paid":
        return counts, amounts, False
    for row in rows:
        if row.get("id") != settlement.get("invoiceId"):
            continue
        category = classify_invoice(row.get("status"), row.get("due_date"), today)
        nominal = row.get("total_amount")
        if category not in ("pending", "overdue") or nominal != settlement.get("amountCents"):
            return counts, amounts, False
        counts[category] -= 1
        counts["paid"] += 1
        if amounts:
            amounts[category] -= nominal
            amounts["paid"] += nominal
            amounts["paidNominal"] += nominal
        return counts, amounts, True
    return counts, amounts, False


def main():
    from google.cloud import firestore
    from google.oauth2 import service_account
    from datetime import datetime
    from zoneinfo import ZoneInfo
    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != "vinnas-del-mar-finance":
        raise ValueError("Wrong project")
    db = firestore.Client(
        project=info["project_id"],
        credentials=service_account.Credentials.from_service_account_info(info))
    today = datetime.now(ZoneInfo("America/Fortaleza")).date()
    mode = os.environ.get("PIX404_MODE", "dry-run")
    months = int(os.environ.get("PIX404_MONTHS", "12"))
    if mode == "diagnose":
        run_diagnose(db, today=today, months=months)
    else:
        run(db, apply=mode == "apply", today=today, months=months)


if __name__ == "__main__":
    main()
