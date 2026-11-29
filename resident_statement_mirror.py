"""Publish only daily totals from the administrative bank statement."""
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from google.cloud import firestore
from google.oauth2 import service_account

MAX_SAFE_CENTS = 9007199254740991


def project_statement(month, source):
    if source.get("statementSchema") != 2:
        return None
    start = date.fromisoformat(source["statementCoverageStart"])
    end = date.fromisoformat(source["statementCoverageEnd"])
    if start > end or start.isoformat()[:7] != month or end.isoformat()[:7] != month:
        raise ValueError("Invalid statement coverage")
    daily = {}
    totals = {"credit": 0, "debit": 0}
    for entry in source["statementEntries"]:
        day = date.fromisoformat(entry["date"])
        kind = entry["type"]
        amount = entry["amountCents"]
        if not start <= day <= end or kind not in totals or type(amount) is not int or not 0 <= amount <= MAX_SAFE_CENTS:
            raise ValueError("Invalid statement entry")
        totals[kind] += amount
        row = daily.setdefault(day.isoformat(), {"credit": 0, "debit": 0})
        row[kind] += amount
    source_totals = source.get("statementTotalsCents")
    if source_totals != totals or any(value > MAX_SAFE_CENTS for value in totals.values()):
        raise ValueError("Statement totals differ")
    return {
        "schema": 1, "from": start.isoformat(), "to": end.isoformat(),
        "days": [{"date": day, **totals} for day, totals in sorted(daily.items())],
        "totalsCents": totals,
        "sourceUpdatedAt": source.get("statementUpdatedAt"),
    }


@firestore.transactional
def publish_month(transaction, db, month):
    source = db.collection("finance_admin").document(month).get(transaction=transaction).to_dict() or {}
    projection = project_statement(month, source)
    if projection is None:
        return False
    transaction.set(db.collection("finance_public").document(month), {"bankStatement": projection}, merge=True)
    return True


def main():
    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    project = "vinnas-del-mar-finance"
    if info.get("project_id") != project:
        raise ValueError("Wrong project")
    creds = service_account.Credentials.from_service_account_info(info)
    db = firestore.Client(project=project, credentials=creds)
    current = datetime.now(ZoneInfo("America/Fortaleza")).date().replace(day=1)
    previous = current - timedelta(days=1)
    for day in (current, previous):
        month = day.strftime("%Y-%m")
        published = publish_month(db.transaction(), db, month)
        print(month, "published" if published else "administrative statement unavailable")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("Resident statement mirror blocked:", type(error).__name__)
        raise SystemExit(1) from None
