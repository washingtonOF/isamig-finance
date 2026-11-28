from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from finance_pagination import collect_pages
from google.cloud import firestore

FORTALEZA = ZoneInfo("America/Fortaleza")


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


def build_statement(client, start, end, invoices, payers, links):
    boundaries=[]
    def capture(start,end,page=1):
        response=client.statement(start,end,page=page)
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
        if row["type"]!="credit" or row["transactionType"].upper()!="PIX": continue
        party=raw["transaction"].get("counterParty")
        name=party.get("name") if isinstance(party,dict) else None
        if isinstance(name,str) and name.strip():
            row["payerName"]=name.strip()[:200]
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
        candidates.append((invoice_id, invoice["payer"], row))

    matches_per_invoice = Counter(invoice_id for invoice_id, _, _ in candidates)
    for invoice_id, payer, row in candidates:
        units = links.get(payer, [])
        if matches_per_invoice[invoice_id] != 1 or len(units) > 1:
            row["matchStatus"] = "ambiguous"
            continue
        row["payerName"] = payers.get(payer, "")
        row["invoiceMatched"] = True
        row["candidateUnits"] = sorted(units)
        row["matchStatus"] = "matched" if units else "unit_unassigned"
    match_counts = Counter(row["matchStatus"] for row in rows if row["type"] == "credit")
    if len(rows)>700: raise ValueError("Document size guard")
    payload={"statementSchema":2,"statementCoverageStart":start,"statementCoverageEnd":end,"statementEntries":rows,"statementTotalsCents":totals,"creditMatchCounts":dict(match_counts),"statementUpdatedAt":firestore.SERVER_TIMESTAMP}
    initial,final=boundaries[0]
    consistent=initial is not None and final is not None and all(pair==(initial,final) for pair in boundaries)
    calculated=initial+totals["credit"]-totals["debit"] if consistent else None
    safe=consistent and all(abs(v)<=9007199254740991 for v in (totals["credit"],totals["debit"],calculated,calculated-final))
    payload["reconciliation"]={"schema":1,"status":("matched" if calculated==final else "difference") if safe else "unavailable","openingCents":initial if safe else None,"closingCents":final if safe else None,"calculatedCents":calculated if safe else None,"differenceCents":calculated-final if safe else None,"coverageStart":start,"coverageEnd":end}
    return payload

def sync_statement(db, client, months=12, *, batch=None, today=None, expected_closing=None):
    today = today or datetime.now(FORTALEZA).date()
    invoices={d.get("id"):d for snap in db.collection("cora_invoice_private").stream() if (d:=snap.to_dict()).get("id")}
    payers={snap.id:(snap.to_dict().get("name") or "") for snap in db.collection("cora_import_private").stream()}
    links={}
    for snap in db.collection("unit_payer_links").stream():
        d=snap.to_dict()
        payer=d.get("payer") or d.get("payerKey") or d.get("payerId")
        if payer: links.setdefault(payer,[]).append(snap.id)
    month=today.replace(day=1)
    for i in range(months):
        next_month=(month.replace(day=28)+timedelta(days=4)).replace(day=1)
        end=min(today,next_month-timedelta(days=1))
        payload = build_statement(client, month.isoformat(), end.isoformat(), invoices, payers, links)
        if i == 0 and expected_closing is not None:
            if payload["reconciliation"]["closingCents"] != expected_closing:
                raise ValueError("Balance and monthly statement have different closing balances")
        ref = db.collection("finance_admin").document(month.strftime("%Y-%m"))
        if batch is None:
            ref.set(payload, merge=True)
        else:
            batch.set(ref, payload, merge=True)
        month=(month-timedelta(days=1)).replace(day=1)
