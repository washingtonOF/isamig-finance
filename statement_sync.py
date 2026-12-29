from collections import Counter
from hashlib import sha256
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from document_hash import document_key
from finance_pagination import collect_pages
from resident_invoice_projection import RESIDENT_UNITS
from google.cloud import firestore

FORTALEZA = ZoneInfo("America/Fortaleza")


def counterparty_document_key(party, *, pepper=None):
    """Return a privacy-preserving CPF/CNPJ key for a bank counterparty.

    The key is HMAC-SHA-256 of the document digits, keyed with the
    configured pepper (see document_hash). A plain SHA-256 is NOT used:
    CPF/CNPJ numbers are enumerable, so an unkeyed hash is reversible
    with a dictionary attack. Raises RuntimeError when no pepper is
    configured; pass ``pepper`` explicitly only in tests.
    """
    if not isinstance(party, dict):
        return None
    document = party.get("document")
    if isinstance(document, dict):
        identity = document.get("identity") or document.get("number")
    else:
        identity = document
    if not isinstance(identity, str):
        return None
    return document_key(identity, pepper=pepper)


def local_payment_day(value):
    if not isinstance(value, str):
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            return stamp.astimezone(FORTALEZA).date().isoformat()
    except ValueError:
        return None
    return None


def _is_confirmed_empty_statement(response, requested_start=None, requested_end=None):
    """Accept a null entries collection only when the bank confirms no movement.

    Cora may return the requested statement period in start/end.date even when
    the period has no entries. Blank dates are also accepted for the documented
    empty shape. In either case, balances and account identity must corroborate
    the empty result; a null collection alone is never treated as empty.
    """
    if not isinstance(response, dict):
        return False
    start = response.get("start")
    end = response.get("end")
    header = response.get("header")
    if not all(isinstance(item, dict) for item in (start, end, header)):
        return False

    start_date = start.get("date")
    end_date = end.get("date")
    blank_dates = start_date in ("", None) and end_date in ("", None)
    if not blank_dates:
        if not isinstance(start_date, str) or not isinstance(end_date, str):
            return False
        try:
            parsed_start = date.fromisoformat(start_date)
            parsed_end = date.fromisoformat(end_date)
            if parsed_start > parsed_end:
                return False
            if requested_start is None or requested_end is None:
                return False
            if not (date.fromisoformat(requested_start) <= parsed_start
                    and parsed_end <= date.fromisoformat(requested_end)):
                return False
        except (TypeError, ValueError):
            return False

    opening = start.get("balance")
    closing = end.get("balance")
    if (type(opening) is not int or type(closing) is not int
            or abs(opening) > 9007199254740991
            or abs(closing) > 9007199254740991 or opening != closing):
        return False
    if not isinstance(header.get("businessName"), str) or not header["businessName"].strip():
        return False
    document = header.get("businessDocument")
    if not isinstance(document, str) or not document.isdigit():
        return False
    aggregations = response.get("aggregations")
    if aggregations is not None:
        if not isinstance(aggregations, dict):
            return False
        if aggregations.get("creditTotal") != 0 or aggregations.get("debitTotal") != 0:
            return False
    return response.get("entries") is None


def build_statement(client, start, end, invoices, payers, links, link_dates=None, attributions=None, settlements=None):
    boundaries=[]
    def capture(start,end,page=1):
        response=client.statement(start,end,page=page)
        if _is_confirmed_empty_statement(response, start, end):
            response = dict(response)
            response["entries"] = []
        def balance(key):
            obj=response.get(key) if isinstance(response,dict) else None
            value=obj.get("balance") if isinstance(obj,dict) else None
            return value if type(value) is int and abs(value)<=9007199254740991 else None
        boundaries.append((balance("start"),balance("end")))
        return response
    entries=collect_pages(capture,start,end,"entries",50)
    rows=[]
    totals={"credit":0,"debit":0}
    for row in entries:
        kind=row["type"].lower()
        amount=row["amount"]
        if kind not in totals or type(amount) is not int or not 0<=amount<=9007199254740991:
            raise ValueError("Unknown movement")
        stamp=datetime.fromisoformat(row["createdAt"].replace("Z","+00:00"))
        if stamp.tzinfo is None: raise ValueError("Missing timezone")
        day=stamp.astimezone(FORTALEZA).date().isoformat()
        if not start<=day<=end: raise ValueError("Outside period")
        description=row["transaction"]["description"]
        if not isinstance(description,str): raise ValueError("Invalid description")
        totals[kind]+=amount
        rows.append({"entryId":row["id"],"date":day,"transactionAt":stamp.astimezone(FORTALEZA).isoformat(),"transactionType":str(row["transaction"].get("type",""))[:100],"description":description[:500],"type":kind,"amountCents":amount})
    for raw, row in zip(entries,rows):
        party = raw["transaction"].get("counterParty")
        if isinstance(party, dict):
            name = party.get("name")
            if isinstance(name, str) and name.strip():
                row["counterPartyName"] = name.strip()[:200]
            document_key = counterparty_document_key(party)
            if document_key:
                row["counterPartyKey"] = document_key
        if row["type"] == "credit" and row["transactionType"].upper() == "PIX":
            name = party.get("name") if isinstance(party, dict) else None
            if isinstance(name, str) and name.strip():
                row["payerName"] = name.strip()[:200]
    candidates = []
    for raw, row in zip(entries, rows):
        if row["type"] != "credit":
            continue
        row["matchStatus"] = "unmatched"
        if row["transactionType"].upper() != "PAYMENT":
            continue
        invoice_id = raw["transaction"].get("id")
        invoice = invoices.get(invoice_id)
        if not invoice or invoice.get("status", "").upper() != "PAID" or invoice.get("total_paid") != row["amountCents"]:
            continue
        if local_payment_day(invoice.get("paid_at")) != row["date"] or not invoice.get("payer"):
            continue
        candidates.append((invoice_id, invoice, row))

    matches_per_invoice = Counter(invoice_id for invoice_id, _, _ in candidates)
    for invoice_id, invoice, row in candidates:
        payer = invoice["payer"]
        units = links.get(payer, [])
        if matches_per_invoice[invoice_id] != 1 or len(units) > 1:
            row["matchStatus"] = "ambiguous"
            continue
        row["payerName"] = payers.get(payer, "")
        row["invoiceMatched"] = True
        row["candidateUnits"] = sorted(units)
        row["matchStatus"] = "matched" if units else "unit_unassigned"
        if units:
            valid_from = (link_dates or {}).get(units[0])
            issued = local_payment_day(invoice.get("created_at"))
            if not valid_from or not issued or issued <= valid_from:
                row["matchStatus"] = "historical_review"
    for row in rows:
        if row["type"] != "credit":
            continue
        key = sha256(row["entryId"].encode()).hexdigest()
        entry = (attributions or {}).get(key)
        if not entry:
            continue
        units = entry.get("units")
        valid_identity = (
            entry.get("amountCents") == row["amountCents"]
            and entry.get("date") == row["date"]
            and isinstance(units, list)
            and all(isinstance(unit, str) and unit in RESIDENT_UNITS for unit in units)
            and len(set(units)) == len(units)
        )
        if valid_identity and len(units) > 1 and entry.get("kind") == "shared_agreement":
            row["candidateUnits"] = sorted(units)
            row["attributionKind"] = "shared_agreement"
            row["matchStatus"] = "shared_agreement_review"
    # Owner-authorized mirror: an internal direct-Pix settlement annotates
    # its Pix entry as linked to the unit/boleto month. Original Cora
    # fields (entryId, date, amount, description) are never rewritten;
    # only attribution fields are added.
    for row in rows:
        if row["type"] != "credit" or row["transactionType"].upper() != "PIX":
            continue
        key = sha256(row["entryId"].encode()).hexdigest()
        settlement = (settlements or {}).get(key)
        if not settlement:
            continue
        if (settlement.get("status") != "paid"
                or settlement.get("unit") not in RESIDENT_UNITS
                or settlement.get("amountCents") != row["amountCents"]
                or settlement.get("paidDate") != row["date"]
                or not isinstance(settlement.get("period"), str)):
            continue
        row["candidateUnits"] = [settlement["unit"]]
        row["attributionKind"] = "direct_pix_settlement"
        row["matchStatus"] = "matched"
        row["settledUnit"] = settlement["unit"]
        row["settledPeriod"] = settlement["period"]
        row["paymentMethod"] = "direct_pix"
    match_counts = Counter(row["matchStatus"] for row in rows if row["type"] == "credit")
    if len(rows)>700: raise ValueError("Document size guard")
    payload={"statementSchema":2,"statementCoverageStart":start,"statementCoverageEnd":end,"statementEntries":rows,"statementTotalsCents":totals,"creditMatchCounts":dict(match_counts),"statementUpdatedAt":firestore.SERVER_TIMESTAMP}
    def unique_bank_balance(index):
        values = {pair[index] for pair in boundaries if pair[index] is not None}
        return next(iter(values)) if len(values) == 1 else None

    initial = unique_bank_balance(0)
    final = unique_bank_balance(1)
    consistent = initial is not None and final is not None
    calculated = initial + totals["credit"] - totals["debit"] if consistent else None
    safe = consistent and all(abs(value) <= 9007199254740991 for value in (
        totals["credit"], totals["debit"], calculated, calculated - final,
    ))
    payload["reconciliation"] = {
        "schema": 1,
        "status": ("matched" if calculated == final else "difference") if safe else "unavailable",
        "openingCents": initial,
        "closingCents": final,
        "calculatedCents": calculated if safe else None,
        "differenceCents": calculated - final if safe else None,
        "coverageStart": start,
        "coverageEnd": end,
    }
    return payload


def _safe_statement_validation_reason(error):
    reason = str(error)
    known_reasons = {
        "Unexpected collection schema", "Unexpected page size", "Missing record identity",
        "Duplicate identity or repeated page", "Invalid pagination continuation",
        "Pagination limit reached", "Unknown movement", "Missing timezone",
        "Outside period", "Invalid description", "Document size guard",
    }
    if reason in known_reasons or reason.startswith("Unexpected collection schema: "):
        return reason
    return "invalid bank data"


def _load_statement_attributions(db):
    """Load only explicit bank-statement attribution records.

    Internal boleto settlements in finance_admin are intentionally excluded:
    they must never be merged into or used to reinterpret original Cora entries.
    """
    return {
        snap.id: snap.to_dict()
        for snap in db.collection("statement_attributions").stream()
    }


def sync_statement(db, client, months=12, *, batch=None, today=None, expected_closing=None):
    today = today or datetime.now(FORTALEZA).date()
    invoices={d.get("id"):d for snap in db.collection("cora_invoice_private").stream() if (d:=snap.to_dict()).get("id")}
    payers={snap.id:(snap.to_dict().get("name") or "") for snap in db.collection("cora_import_private").stream()}
    links={}
    link_dates={}
    for snap in db.collection("unit_payer_links").stream():
        d=snap.to_dict()
        payer=d.get("payer") or d.get("payerKey") or d.get("payerId")
        if payer:
            links.setdefault(payer,[]).append(snap.id)
            stamp = d.get("updatedAt")
            if isinstance(stamp, datetime) and stamp.tzinfo is not None:
                link_dates[snap.id] = stamp.astimezone(FORTALEZA).date().isoformat()
    attributions = _load_statement_attributions(db)
    settlements = {}
    probe = today.replace(day=1)
    for _ in range(months + 2):
        doc = db.collection("finance_admin").document(
            "direct_pix_404_" + probe.strftime("%Y-%m")).get().to_dict()
        if doc and doc.get("status") == "paid" and isinstance(doc.get("receiptKey"), str):
            settlements[doc["receiptKey"]] = doc
        probe = (probe - timedelta(days=1)).replace(day=1)
    month=today.replace(day=1)
    for i in range(months):
        next_month=(month.replace(day=28)+timedelta(days=4)).replace(day=1)
        end=min(today,next_month-timedelta(days=1))
        try:
            payload = build_statement(client, month.isoformat(), end.isoformat(), invoices, payers, links, link_dates, attributions, settlements)
        except ValueError as error:
            print("Statement validation blocked:", _safe_statement_validation_reason(error))
            raise
        if i == 0 and expected_closing is not None:
            closing = payload["reconciliation"]["closingCents"]
            if closing != expected_closing:
                print("Statement publication blocked:", "closing unavailable" if closing is None else "closing differs from balance")
                raise ValueError("Balance and monthly statement closing could not be confirmed")
        ref = db.collection("finance_admin").document(month.strftime("%Y-%m"))
        if batch is None:
            ref.set(payload, merge=True)
        else:
            batch.set(ref, payload, merge=True)
        month=(month-timedelta(days=1)).replace(day=1)
