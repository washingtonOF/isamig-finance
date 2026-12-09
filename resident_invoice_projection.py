"""Read-only Cora mirror projection. Explicit historical scope required."""
from datetime import date
from document_hash import cpf_key, stored_document_key
from finance_classification import classify_invoice

def payer_key(cpf, *, pepper=None):
    """HMAC-SHA-256 key for a CPF (11 digits), else ``None``.

    The key is keyed with the configured pepper (see document_hash); a
    plain SHA-256 of a CPF is reversible by dictionary and must not be
    used. Pass ``pepper`` explicitly only in tests.
    """
    return cpf_key(cpf, pepper=pepper)

RESIDENT_UNITS = frozenset(str(f*100+n) for f in range(1,7) for n in range(1,5 if f<6 else 3))

def project(unit, uid, account, registry, link, all_links, invoices, month, today, confirmed_from, monetary_verified=False):
    if unit not in RESIDENT_UNITS or account.get("unit") != unit or account.get("status") != "approved" or not (account.get("role") in ("resident","administrative") or (unit=="204" and account.get("role")=="master")):
        raise ValueError("Pilot account not eligible")
    if not uid or not account.get("email") or account["email"].strip().lower()!=str(registry.get("email","")).strip().lower():
        raise ValueError("Identity mismatch")
    # Prefer the stored HMAC key (registry["cpfKey"]); derive it from the
    # legacy plaintext "cpf" only until the migration removes that field.
    payer = stored_document_key(registry)
    if not payer or link.get("payer")!=payer or [u for u,v in all_links.items() if v.get("payer")==payer]!=[unit]:
        raise ValueError("Ambiguous payer")
    start=date.fromisoformat(confirmed_from)
    result=[]
    seen=set()
    for invoice in invoices:
        if invoice.get("payer")!=payer: continue
        due=date.fromisoformat(invoice["due_date"])
        if due<start or due.strftime("%Y-%m")!=month: continue
        identity=invoice["id"]
        if identity in seen: raise ValueError("Duplicate invoice")
        seen.add(identity)
        status=classify_invoice(invoice["status"],invoice["due_date"],today)
        if status=="unclassified": raise ValueError("Unknown status")
        amount=invoice.get("total_amount")
        result.append({"createdDate":str(invoice.get("created_at",""))[:10],"dueDate":due.isoformat(),"paidDate":str(invoice.get("paid_at") or "")[:10],"status":status,"amountCents":amount if monetary_verified and type(amount) is int and 0<=amount<=9007199254740991 else None})
    return {"paymentSchema":1,"authorizedUid":uid,"paymentEnabled":False,"invoices":result}
