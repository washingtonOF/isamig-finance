"""Pilot projection writer; requires explicit scope authorization before execution."""
import re
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from google.cloud import firestore
from document_hash import document_key, stored_document_key
from resident_invoice_projection import project, RESIDENT_UNITS
from cora_client import CoraClient
from resident_payment_validation import valid_pix
from finance_classification import classify_invoice
import time

def description_allows_bill(description, unit, direct_settlement=None,
                            invoice_id=None):
    """Whether a verified bill survives the description unit check.

    Normally the Cora service description must name exactly this unit.
    The one exception is unit 404 with a validated internal direct-Pix
    settlement for this very invoice: the settlement document (schema,
    unit, period, amount and receipt already checked by the caller, and
    amount/open-status re-checked against the live row before the bill
    is marked paid) identifies the boleto even when the description
    names no unit at all. A description naming a different unit still
    drops the bill -- that is a conflict, not missing information.
    """
    units_named = set(re.findall(
        r"\b(?:unidade|apartamento|ap)\s*[:#-]?\s*(\d{3})\b",
        description or "", re.I))
    if units_named == {unit}:
        return True
    return (not units_named and unit == "404"
            and bool(direct_settlement)
            and direct_settlement.get("invoiceId") == invoice_id)

def sync(db, auth, confirmed_from, month, unit="102"):
    if unit not in RESIDENT_UNITS: raise ValueError("Invalid resident unit")
    accounts=list(db.collection("users").where("unit","==",unit).stream())
    approved=[s for s in accounts if s.to_dict().get("status")=="approved"]
    if unit=="204":
        identity=auth.get_user_by_email("washington.s.souza@gmail.com")
        if not any(p.provider_id=="google.com" for p in identity.provider_data): raise ValueError("Master provider mismatch")
        uid=identity.uid
        def read_account(transaction=None):
            return {"unit":"204","role":"master","status":"approved","email":identity.email}
    else:
        if len(approved)!=1: raise ValueError("Ambiguous account")
        uid=approved[0].id
        identity=auth.get_user(uid)
        def read_account(transaction=None):
            return approved[0].reference.get(transaction=transaction).to_dict()
    if identity.disabled or not identity.email_verified: raise ValueError("Unverified account")
    today=datetime.now(ZoneInfo("America/Fortaleza")).date()
    link=db.collection("unit_payer_links").document(unit).get().to_dict() or {}
    payer=link.get("payer")
    registry=db.collection("residents").document(unit).get().to_dict() or {}
    if not payer or stored_document_key(registry)!=payer or registry.get("email")!=identity.email:
        raise ValueError("Identity mismatch")
    client=CoraClient()
    details={}
    for snap in db.collection("cora_invoice_private").where("payer","==",payer).stream():
        row=snap.to_dict()
        if not str(row.get("due_date","")).startswith(month+"-"): continue
        time.sleep(5)
        detail=client.invoice_details(row["id"])
        document=(detail.get("customer") or {}).get("document") or {}
        if detail.get("id")!=row["id"] or document_key(document.get("identity"))!=payer:
            raise ValueError("Detail identity mismatch")
        services=detail.get("services") or []
        description="; ".join(str(x.get("name",""))[:255] for x in services if isinstance(x,dict))[:500]
        pix=(detail.get("pix") or {}).get("emv")
        slip=((detail.get("payment_options") or {}).get("bank_slip") or {})
        url=slip.get("url")
        
        from urllib.parse import urlsplit
        parsed=urlsplit(url) if isinstance(url,str) else None
        
        safe_url=url if parsed and parsed.scheme=="https" and parsed.hostname and (parsed.hostname in ("cora.com.br","storage.googleapis.com") or parsed.hostname.endswith(".cora.com.br")) and not parsed.username and not parsed.password and parsed.port in (None,443) else None
        details[row["id"]]=(description,valid_pix(pix),detail.get("status"),detail.get("paid_at"),datetime.now(timezone.utc),pix,safe_url)
    print("Details checked:",len(details),"valid Pix:",sum(x[1] for x in details.values()))
    @firestore.transactional
    def write(transaction):
        scope = db.collection("resident_projection_scopes").document(unit).get(transaction=transaction).to_dict() or {}
        if scope.get("enabled", True) is not True or scope.get("authorizedUid", uid) != uid:
            raise ValueError("Projection scope restricted")
        if confirmed_from < scope.get("confirmedFrom", confirmed_from):
            raise ValueError("Projection coverage changed")
        account=read_account(transaction)
        if identity.email!=account.get("email"): raise ValueError("Auth mismatch")
        registry=db.collection("residents").document(unit).get(transaction=transaction).to_dict()
        links={s.id:s.to_dict() for s in db.collection("unit_payer_links").stream(transaction=transaction)}
        invoices=[s.to_dict() for s in db.collection("cora_invoice_private").where("payer","==",links[unit]["payer"]).stream(transaction=transaction)]
        payload=project(unit,uid,account,registry,links[unit],links,invoices,month,today,confirmed_from,True)
        direct_settlement = None
        if unit == "404":
            direct_settlement = db.collection("finance_admin").document("direct_pix_404_" + month).get(transaction=transaction).to_dict()
            if direct_settlement and direct_settlement.get("status") != "paid":
                direct_settlement = None
            if direct_settlement and (
                direct_settlement.get("schema") != 1
                or direct_settlement.get("unit") != "404"
                or direct_settlement.get("period") != month
                or direct_settlement.get("status") != "paid"
                or type(direct_settlement.get("amountCents")) is not int
                or direct_settlement.get("amountCents") < 0
                or not isinstance(direct_settlement.get("invoiceId"), str)
                or not isinstance(direct_settlement.get("receiptKey"), str)
            ):
                raise ValueError("Invalid direct Pix settlement")
        selected=[row for row in invoices if row.get("payer")==links[unit]["payer"] and str(row.get("due_date","")).startswith(month+"-") and row["due_date"]>=confirmed_from]
        if len(selected)!=len(payload["invoices"]): raise ValueError("Projection mismatch")
        verified_bills=[]
        for row, bill in zip(selected,payload["invoices"]):
            if row["id"] not in details: raise ValueError("Missing detail")
            description, pix_valid, status, paid_at, checked_at, pix, slip_url = details[row["id"]]
            if not description_allows_bill(description, unit,
                                           direct_settlement, row["id"]):
                continue
            verified_bills.append(bill)
            bill["description"]=description
            if not isinstance(status,str): raise ValueError("Missing live status")
            category=classify_invoice(status,row["due_date"],today)
            if category=="unclassified":
                bill["status"]="processing" if status.upper() in ("PROCESSING","IN_PAYMENT") else "unknown"
            else:
                bill["status"]=category
            bill["paidDate"]=str(paid_at or "")[:10] if category=="paid" else ""
            if direct_settlement and direct_settlement.get("invoiceId") == row["id"]:
                if (category not in ("pending", "overdue")
                        or direct_settlement.get("amountCents") != row.get("total_amount")
                        or direct_settlement.get("unit") != unit
                        or direct_settlement.get("receiptKey") == ""
                        or not isinstance(direct_settlement.get("paidDate"), str)
                        or len(direct_settlement["paidDate"]) != 10):
                    raise ValueError("Direct Pix settlement does not match one open invoice")
                bill["status"] = "paid"
                bill["paidDate"] = direct_settlement["paidDate"]
                bill["paymentMethod"] = "direct_pix"
                bill["paymentReference"] = direct_settlement["receiptKey"]
            bill["bankCheckedAt"]=checked_at.isoformat()
            if slip_url and bill["status"] in ("pending","overdue") and status.upper() in ("OPEN","LATE","OVERDUE"):
                bill["boletoUrl"]=slip_url
                bill["boletoExpiresAt"]=(checked_at+timedelta(minutes=30)).isoformat()
            if pix_valid and bill["status"] in ("pending","overdue") and status.upper() in ("OPEN","LATE","OVERDUE"):
                bill["pixCode"]=pix
                bill["pixExpiresAt"]=(checked_at+timedelta(minutes=30)).isoformat()
        payload["invoices"]=verified_bills
        payload["paymentEnabled"]=any("pixCode" in bill for bill in payload["invoices"])
        payload["updatedAt"]=firestore.SERVER_TIMESTAMP
        transaction.set(db.collection("finance_units").document(unit).collection("months").document(month),payload)
        # Backfill an explicit scope in the same transaction so the rules
        # never need permissive defaults for a projected unit. Identity was
        # verified above; a restricted scope already raised before this.
        scope_doc={"enabled":True,"authorizedUid":uid,
                   "confirmedFrom":min(scope.get("confirmedFrom") or confirmed_from,confirmed_from),
                   "updatedAt":firestore.SERVER_TIMESTAMP}
        transaction.set(db.collection("resident_projection_scopes").document(unit),scope_doc,merge=True)
    write(db.transaction())

def sync_authorized_residents(db, auth, month):
    """Refresh only identity-verified resident projections and report every unit."""
    refreshed=[]
    skipped={}
    blocked=[]
    for unit in sorted(RESIDENT_UNITS):
        if unit in ("401","501"):
            skipped[unit]="shared payer agreement; individual allocation is not authorized"
            print("Projection skipped:",unit,skipped[unit])
            continue
        try:
            if unit=="204":
                identity=auth.get_user_by_email("washington.s.souza@gmail.com")
                if identity.disabled or not identity.email_verified:
                    raise ValueError("Master identity is not verified")
                uid=identity.uid
            else:
                registry=db.collection("residents").document(unit).get().to_dict() or {}
                registry_email=str(registry.get("email","")).strip().lower()
                if not registry_email:
                    skipped[unit]="resident registry email missing"
                    print("Projection skipped:",unit,skipped[unit])
                    continue
                candidates=[]
                for snap in db.collection("users").where("unit","==",unit).stream():
                    account=snap.to_dict() or {}
                    if account.get("status")!="approved" or account.get("role") not in ("resident","administrative"):
                        continue
                    if str(account.get("email","")).strip().lower()!=registry_email:
                        continue
                    identity=auth.get_user(snap.id)
                    if identity.disabled or not identity.email_verified:
                        continue
                    if str(identity.email or "").strip().lower()!=registry_email:
                        continue
                    candidates.append(snap)
                if len(candidates)!=1:
                    skipped[unit]="no unique approved account matching the verified resident registry"
                    print("Projection skipped:",unit,skipped[unit],"candidates:",len(candidates))
                    continue
                uid=candidates[0].id
            scope=db.collection("resident_projection_scopes").document(unit).get().to_dict() or {}
            start=max("2025-12-01",scope.get("confirmedFrom") or "2025-12-01")
            if scope.get("enabled", True) is not True or scope.get("authorizedUid", uid) != uid:
                skipped[unit]="projection scope restricted"
                print("Projection skipped:",unit,skipped[unit])
                continue
            y,m=map(int,month.split("-"))
            periods=[f"{(y*12+m-1-i)//12:04d}-{(y*12+m-1-i)%12+1:02d}" for i in range(12)]
            for period in periods:
                if period>=start[:7]:
                    sync(db,auth,start,period,unit)
            refreshed.append(unit)
            print("Projection refreshed:",unit)
        except Exception as exc:
            blocked.append(unit)
            print("Projection blocked:",unit,type(exc).__name__)
    print("Projection audit:",len(refreshed),"refreshed;",len(skipped),"skipped;",len(blocked),"blocked; total units:",len(RESIDENT_UNITS))
    if blocked:
        raise RuntimeError("Projection blocked for units: "+",".join(blocked))
    return {"refreshed":refreshed,"skipped":skipped,"blocked":blocked,"complete":not skipped}
