import os,json,hashlib,time
from datetime import date,datetime,timedelta,timezone
from zoneinfo import ZoneInfo
from urllib.error import HTTPError
from google.oauth2 import service_account
from google.cloud import firestore
from cora_client import CoraClient
from cora_boleto import boleto_link, safe_boleto_url
from document_hash import document_key
from finance_pagination import collect_pages
from finance_classification import classify_invoice, summarize_invoices

# Marker stored on finance_admin/{period} (never finance_public): the
# receiptKey of the unit-404 direct-Pix settlement already reflected in
# that period's invoiceCounts/invoiceAmountsCents. The scheduled run only
# refreshes the most recent months, so a settlement written for an older
# month (e.g. Jun-Sep) would otherwise never reach the admin totals.
# Scanning the last 12 months for a marker mismatch makes the totals
# catch up exactly once per settlement: counts/amounts are always
# recomputed from fresh Cora rows before adjust_admin_totals runs, so
# reprocessing can never double-count, and once the marker equals the
# receiptKey the month drops out of the retroactive scan again.
DIRECT_PIX_TOTALS_MARKER = "directPix404TotalsReceiptKey"
DIRECT_PIX_RETRO_MONTHS = 12


def _valid_receipt_key(value):
    return (isinstance(value, str) and len(value) == 64
            and all(ch in "0123456789abcdef" for ch in value))


def direct_pix_totals_needs_refresh(settlement, aggregate):
    """True when a paid 404 settlement is not yet in the period totals."""
    if not settlement or settlement.get("status") != "paid":
        return False
    receipt = settlement.get("receiptKey")
    if not _valid_receipt_key(receipt):
        return False
    return (aggregate or {}).get(DIRECT_PIX_TOTALS_MARKER) != receipt


def direct_pix_totals_marker(rows, settlement, today, adjusted):
    """Marker value to store with the recomputed totals, or None.

    Written in the same batch as the totals when the settlement was
    adjusted into them, and also when Cora already shows the settled
    boleto as paid (totals already reflect it; without the marker the
    month would be reprocessed on every run). A settlement whose boleto
    is missing, cancelled or amount-mismatched gets no marker, so the
    retroactive scan keeps retrying it instead of silently giving up.
    """
    if not settlement or settlement.get("status") != "paid":
        return None
    receipt = settlement.get("receiptKey")
    if not _valid_receipt_key(receipt):
        return None
    if adjusted:
        return receipt
    for row in rows:
        if row.get("id") != settlement.get("invoiceId"):
            continue
        if (row.get("total_amount") == settlement.get("amountCents")
                and classify_invoice(row.get("status"),
                                     row.get("due_date"), today) == "paid"):
            return receipt
        return None
    return None


def scan_month_limit(recent_months, selected_month):
    """Months to walk back from the selected/current month.

    None means the unbounded historical walk (recent_months == 0).
    A bounded recent window still scans 12 months so retroactive
    direct-Pix settlements can trigger their totals refresh.
    """
    if selected_month:
        return 1
    if recent_months:
        return max(recent_months, DIRECT_PIX_RETRO_MONTHS)
    return None


def should_refresh_month(processed_months, recent_months, selected_month,
                         progress_exists, aggregate_exists, aggregate,
                         settlement):
    """Decide whether one scanned month is reprocessed from Cora."""
    if processed_months < (recent_months or 1):
        return True
    if (processed_months < DIRECT_PIX_RETRO_MONTHS
            and direct_pix_totals_needs_refresh(settlement, aggregate)):
        return True
    if selected_month or recent_months:
        # Beyond the recent window a bounded run only reprocesses for
        # the direct-Pix marker above; missing progress/aggregates of
        # older months stay with the unbounded historical walk.
        return False
    return (not progress_exists or not aggregate_exists
            or not (aggregate or {}).get("monetaryDataAvailable"))


def summarize_amounts(rows, today):
    def cents(value):
        return type(value) is int and 0 <= value <= 9007199254740991

    totals = dict(total=0, paid=0, pending=0, overdue=0, cancelled=0, paidNominal=0)
    for row in rows:
        if row.get("currency", "BRL") != "BRL":
            return None
        nominal = row.get("total_amount")
        if not cents(nominal):
            return None
        category = classify_invoice(row["status"], row.get("due_date"), today)
        if category == "paid":
            received = row.get("total_paid")
            if not cents(received):
                return None
            totals["paidNominal"] += nominal
            totals["paid"] += received
        else:
            totals[category] += nominal
        totals["total"] += nominal
    return totals if all(cents(value) for value in totals.values()) else None


def main():
    info=json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id")!="vinnas-del-mar-finance": raise ValueError("Wrong project")
    db=firestore.Client(project=info["project_id"],credentials=service_account.Credentials.from_service_account_info(info))
    client=CoraClient()
    today=datetime.now(ZoneInfo("America/Fortaleza")).date()
    def retry(fn,*args,**kwargs):
        for attempt in range(5):
            try:
                time.sleep(5)
                return fn(*args,**kwargs)
            except HTTPError as e:
                if e.code not in (429,500,502,503,504) or attempt==4: raise
                header=e.headers.get("Retry-After","") if e.headers else ""
                delay=int(header) if header.isdigit() else 60
                if delay>300: raise
                time.sleep(max(5,delay))
    selected_month = os.environ.get("CORA_BILL_MONTH", "").strip()
    if selected_month:
        selected = date.fromisoformat(selected_month + "-01")
        if selected.strftime("%Y-%m") != selected_month or selected > today or selected.year < 2019:
            raise ValueError("Invalid boleto month")
    else:
        selected = today
    year,month=selected.year,selected.month
    recent_months = int(os.environ.get("CORA_RECENT_MONTHS", "0"))
    if recent_months < 0:
        raise ValueError("Invalid recent months")
    if selected_month:
        recent_months = 1
    if not recent_months and os.environ.get("CORA_CURRENT_ONLY") == "1":
        recent_months = 1
    scan_limit = scan_month_limit(recent_months, bool(selected_month))
    processed_months = 0
    while year>=2019:
        start=date(year,month,1)
        end = min(today, date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1))
        period=start.strftime("%Y-%m")
        checkpoint=db.collection("cora_history_progress").document(period)
        progress=checkpoint.get()
        aggregate=db.collection("finance_admin").document(period).get()
        aggregate_data = aggregate.to_dict() or {}
        # The settlement document is read up front inside the retroactive
        # window so a marker mismatch can pull an older month into this
        # run; beyond it, it is only read if the month refreshes anyway.
        settlement_loaded = processed_months < DIRECT_PIX_RETRO_MONTHS
        settlement = (db.collection("finance_admin").document(
            "direct_pix_404_" + period).get().to_dict()
            if settlement_loaded else None)
        if should_refresh_month(processed_months, recent_months,
                                bool(selected_month), progress.exists,
                                aggregate.exists, aggregate_data, settlement):
            rows=collect_pages(lambda *args,**kwargs:retry(client.invoices,*args,**kwargs),start.isoformat(),end.isoformat(),"items",20)
            counts = summarize_invoices(rows, today)
            if counts["unclassified"]:
                raise ValueError("Unclassified invoice status")
            amounts = summarize_amounts(rows, today)
            if amounts is None:
                raise ValueError("Invalid invoice amounts")
            # Internal direct-Pix settlement (unit 404) is reflected in the
            # admin totals when the settled boleto is in this period's rows;
            # the Cora invoice itself stays open (read-only integration).
            # counts/amounts were just recomputed from the fresh Cora rows
            # above, so adjusting here can never double-count a settlement
            # that a previous run already reflected.
            from pix404_settlement import adjust_admin_totals
            if not settlement_loaded:
                settlement = db.collection("finance_admin").document(
                    "direct_pix_404_" + period).get().to_dict()
            counts, amounts, adjusted = adjust_admin_totals(
                rows, settlement, today, counts, amounts)
            totals_marker = direct_pix_totals_marker(
                rows, settlement, today, adjusted)

            invoices = {}
            candidates = {}
            for row in rows:
                key = hashlib.sha256(row["id"].encode()).hexdigest()
                ref = db.collection("cora_invoice_private").document(key)
                previous = ref.get().to_dict() or {}
                payer = previous.get("payer")
                now = datetime.now(timezone.utc)
                url = safe_boleto_url(previous.get("boletoUrl"))
                expires = previous.get("boletoExpiresAt")
                checked = previous.get("boletoCheckedAt")
                retry_after = now - timedelta(hours=6)
                cached = url and (expires is None or isinstance(expires, datetime) and expires.tzinfo is not None and expires > now)
                checked_recently = isinstance(checked, datetime) and checked.tzinfo is not None and checked > retry_after
                detail = None
                if not payer or selected_month or (not cached and (url or not checked_recently)):
                    try:
                        detail = retry(client.invoice_details, row["id"])
                    except HTTPError as error:
                        if error.code not in (404, 410) or not payer:
                            raise
                    if detail is not None and detail.get("id") != row["id"]:
                        raise ValueError("Invoice detail identity mismatch")
                    checked = datetime.now(timezone.utc)
                    url, expires = boleto_link(detail or {}, checked)
                elif not cached:
                    url, expires = None, None
                if not payer and detail is not None:
                    customer = detail.get("customer") or {}
                    document = customer.get("document") or {}
                    identity = document.get("identity", "") if isinstance(document, dict) else ""
                    digits = "".join(ch for ch in str(identity) if ch in "0123456789")
                    name = customer.get("name")
                    if len(digits) in (11, 14) and isinstance(name, str) and name.strip():
                        # HMAC key (document_hash): never a plain SHA-256 of
                        # the document, which is reversible by dictionary.
                        # The document id IS the key; the plaintext document,
                        # e-mail and phone are NOT persisted -- the payer name
                        # is the only personal data this import still stores,
                        # because statement_sync displays it as payerName.
                        payer = document_key(digits)
                        candidate = db.collection("cora_import_private").document(payer)
                        if candidate not in candidates and not candidate.get().exists:
                            candidates[candidate] = {
                                "name": name.strip(),
                                "suggestedUnit": None, "source": "cora",
                                "status": "pending_review", "importedAt": firestore.SERVER_TIMESTAMP,
                            }
                payload = {k: row.get(k) for k in ("id", "status", "created_at", "due_date", "paid_at", "total_amount", "total_paid", "fine_paid", "interest_paid", "discount_paid", "payment_form")}
                invoices[ref] = dict(
                    payload, payer=payer, updatedAt=firestore.SERVER_TIMESTAMP,
                    boletoUrl=url, boletoExpiresAt=expires,
                    boletoCheckedAt=checked,
                )

            if len(invoices) + len(candidates) + 3 > 500:
                raise ValueError("Atomic publication exceeds batch capacity")
            batch = db.batch()
            for ref, payload in invoices.items():
                batch.set(ref, payload)
            for ref, payload in candidates.items():
                batch.create(ref, payload)
            summary = {
                "period": period, "coverageStart": start.isoformat(),
                "coverageEnd": end.isoformat(),
                "invoiceCounts": dict(counts, total=len(rows)),
                "invoiceUpdatedAt": firestore.SERVER_TIMESTAMP,
                "scope": "invoice_query_period",
            }
            batch.set(db.collection("finance_public").document(period), {
                **summary, "updatedAt": firestore.SERVER_TIMESTAMP,
            }, merge=True)
            batch.set(db.collection("finance_admin").document(period), {
                **summary, "updatedAt": firestore.SERVER_TIMESTAMP,
                "monetaryDataAvailable": True, "invoiceAmountsCents": amounts,
                "monetarySchemaVerified": True,
                # Same batch as the totals it describes; None clears a
                # stale marker when the recomputed totals no longer
                # reflect a settlement. Admin-only document: the marker
                # is a receipt hash and never goes to finance_public.
                DIRECT_PIX_TOTALS_MARKER: totals_marker,
            }, merge=True)
            batch.set(checkpoint, {
                "count": len(rows), "completedAt": firestore.SERVER_TIMESTAMP,
                "start": start.isoformat(), "end": end.isoformat(),
            })
            batch.commit()
            created = len(candidates)
            available = sum(bool(payload["boletoUrl"]) for payload in invoices.values())
            print(period,"boletos",len(rows),"novos pagadores",created,"links oficiais",available,"pix404_totals_adjusted",int(adjusted),flush=True)
        processed_months += 1
        if scan_limit is not None and processed_months >= scan_limit:
            break
        month-=1
        if month==0: year-=1;month=12
if __name__=="__main__":
    try: main()
    except Exception as e:
        print("Importacao interrompida:",type(e).__name__,getattr(e,"code","") if isinstance(e,HTTPError) else "",flush=True)
        raise SystemExit(1) from None
