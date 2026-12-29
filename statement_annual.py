"""Annual Cora statement probe/export (read-only).
probe: counts per year/month from Firestore finance_admin YYYY-MM docs and
Cora API probing backwards month by month until empty/error (counts only).
export: CSV per year from synced statementEntries (artifact, never log rows).
"""
import csv, os, json
from collections import Counter
from datetime import date, timedelta

def month_range(y,m):
    s=date(y,m,1); e=(s.replace(day=28)+timedelta(days=4)).replace(day=1)-timedelta(days=1); return s,e
def prev_month(y,m): return (y-1,12) if m==1 else (y,m-1)

def probe_firestore(db):
    out={}
    for snap in db.collection("finance_admin").stream():
        if len(snap.id)==7 and snap.id[4]=="-":
            d=snap.to_dict() or {}; rows=d.get("statementEntries") or []
            out[snap.id]={"entries":len(rows),"coverageStart":d.get("statementCoverageStart"),"coverageEnd":d.get("statementCoverageEnd")}
    return dict(sorted(out.items()))

def probe_cora(client, today=None, max_months=120):
    """Walk backwards; stop after 3 consecutive confirmed-empty months."""
    today=today or date.today(); y,m=today.year,today.month; out={}; empty=0
    for _ in range(max_months):
        s,e=month_range(y,m); e=min(e,today)
        try:
            from finance_pagination import collect_pages
            rows=collect_pages(client.statement,s.isoformat(),e.isoformat(),"entries",50)
            out[f"{y:04d}-{m:02d}"]={"entries":len(rows)}
            empty=empty+1 if not rows else 0
            if empty>=3: break
        except Exception as exc:
            out[f"{y:04d}-{m:02d}"]={"error":type(exc).__name__}; break
        y,m=prev_month(y,m)
    return dict(sorted(out.items()))

def export_year(db,year,outdir):
    rows=[]
    for m in range(1,13):
        snap=db.collection("finance_admin").document(f"{year:04d}-{m:02d}").get()
        d=snap.to_dict() or {}
        for r in d.get("statementEntries") or []:
            rows.append(r)
    rows.sort(key=lambda r:(r.get("date",""),r.get("transactionAt","")))
    os.makedirs(outdir,exist_ok=True); path=os.path.join(outdir,f"extrato-cora-{year}.csv")
    fields=["date","transactionAt","type","transactionType","description","amountCents","payerName","counterPartyName","matchStatus","candidateUnits","settledUnit","settledPeriod","entryId"]
    with open(path,"w",newline="",encoding="utf-8-sig") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore",delimiter=";"); w.writeheader()
        for r in rows:
            r=dict(r); r["candidateUnits"]=",".join(r.get("candidateUnits") or []); w.writerow(r)
    return path,len(rows)

def main():
    from google.cloud import firestore
    from google.oauth2 import service_account
    info=json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    assert info.get("project_id")=="vinnas-del-mar-finance"
    db=firestore.Client(project=info["project_id"],credentials=service_account.Credentials.from_service_account_info(info))
    mode=os.environ.get("STATEMENT_MODE","probe")
    print("firestore_months",json.dumps(probe_firestore(db)))
    if mode in ("probe","probe-cora"):
        from cora_client import CoraClient
        print("cora_months",json.dumps(probe_cora(CoraClient())))
    elif mode=="export":
        for y in range(int(os.environ["YEAR_FROM"]),int(os.environ["YEAR_TO"])+1):
            p,n=export_year(db,y,os.environ.get("OUTDIR","extratos")); print("exported",y,n)
if __name__=="__main__": main()
