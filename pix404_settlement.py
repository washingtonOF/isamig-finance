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
from datetime import date, timedelta

UNIT = "404"
AMOUNT_CENTS = 25000
WINDOW_BEFORE_DAYS = 45
WINDOW_AFTER_DAYS = 15
OPEN_STATUSES = {"OPEN", "PENDING", "LATE", "OVERDUE"}
REVERSAL_WORDS = ("md06", "estorno", "devolucao", "refund", "reversal")


def _norm(text):
    return " ".join(
        "".join(c for c in unicodedata.normalize("NFD", str(text).casefold())
                if not unicodedata.combining(c)).split())


def _day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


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
                    and name_matches(row.get("payerName")
                                     or row.get("counterPartyName"),
                                     resident_names))):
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
        elif name_fallback_ok and name_matches(
                row.get("payerName") or row.get("counterPartyName"),
                resident_names):
            method = "payer_name"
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
    apply = os.environ.get("PIX404_MODE", "dry-run") == "apply"
    months = int(os.environ.get("PIX404_MONTHS", "12"))
    run(db, apply=apply, today=today, months=months)


if __name__ == "__main__":
    main()
