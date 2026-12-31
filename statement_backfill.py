"""Historical Cora statement backfill into finance_admin/{YYYY-MM}.

Owner-authorized one-off/manual job. Default mode is dry-run: it reads the
Cora statement and the current Firestore month documents and prints counts
only (period, existing/Cora/new/already/existing-only/conflicts/total).
Apply mode unions entries by entryId and never deletes: existing entries
and their annotations win, Cora only adds missing entries/fields. Any
core-field conflict for the same entryId aborts before any write, and all
months are written in a single batch. Re-running is idempotent (new=0).
Nothing is written back to Cora; no names/documents are printed.
"""
import json
import os
from collections import Counter
from datetime import date, datetime, timedelta

try:
    from google.cloud import firestore
except Exception:  # local unit tests without the Firestore SDK
    firestore = None

CORE_FIELDS = ("date", "transactionAt", "type", "transactionType",
               "description", "amountCents")
MIN_PERIOD = "2023-04"
MAX_PERIOD = "2026-12"
MAX_MONTHS = 40
MAX_ENTRIES = 700


def _parse_period(value):
    if not isinstance(value, str) or len(value) != 7 or value[4] != "-":
        raise ValueError("Invalid period")
    year, month = int(value[:4]), int(value[5:])
    date(year, month, 1)
    return year, month


def period_list(start=MIN_PERIOD, end="2025-11", extra="2026-12"):
    """Inclusive YYYY-MM list start..end plus optional extra period(s)."""
    sy, sm = _parse_period(start)
    ey, em = _parse_period(end)
    if not (MIN_PERIOD <= start <= end <= MAX_PERIOD):
        raise ValueError("Period range outside allowed bounds")
    periods = []
    year, month = sy, sm
    while (year, month) <= (ey, em):
        periods.append(f"{year:04d}-{month:02d}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    for item in (extra or "").split(","):
        item = item.strip()
        if not item:
            continue
        _parse_period(item)
        if not (MIN_PERIOD <= item <= MAX_PERIOD):
            raise ValueError("Extra period outside allowed bounds")
        if item not in periods:
            periods.append(item)
    if len(periods) > MAX_MONTHS:
        raise ValueError("Too many months")
    return sorted(periods)


def month_bounds(period, today):
    year, month = _parse_period(period)
    start = date(year, month, 1)
    next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    end = min(today, next_month - timedelta(days=1))
    if end < start:
        raise ValueError("Period starts in the future")
    return start.isoformat(), end.isoformat()


def _index_entries(rows, label):
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ValueError(f"Invalid {label} entries")
    indexed = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("entryId"), str) \
                or not row["entryId"]:
            raise ValueError(f"Invalid {label} entry identity")
        if row["entryId"] in indexed:
            raise ValueError(f"Duplicate {label} entry identity")
        indexed[row["entryId"]] = row
    return indexed


def merge_entries(existing_rows, cora_rows):
    """Union by entryId. Existing row wins; Cora fills only missing fields.

    Returns (rows, counts). A conflict is the same entryId with different
    core bank fields; conflicts are counted, never silently overwritten.
    """
    existing = _index_entries(existing_rows, "existing")
    cora = _index_entries(cora_rows, "Cora")
    rows = []
    conflicts = 0
    new = 0
    for entry_id, cora_row in cora.items():
        old = existing.get(entry_id)
        if old is None:
            rows.append(dict(cora_row))
            new += 1
            continue
        if any(old.get(field) != cora_row.get(field) for field in CORE_FIELDS):
            conflicts += 1
        merged = dict(cora_row)
        merged.update(old)  # existing entries/annotations are preserved
        rows.append(merged)
    existing_only = 0
    for entry_id, old in existing.items():
        if entry_id not in cora:
            rows.append(dict(old))
            existing_only += 1
    rows.sort(key=lambda r: (str(r.get("date", "")),
                             str(r.get("transactionAt", "")),
                             r["entryId"]))
    if len(rows) > MAX_ENTRIES:
        raise ValueError("Document size guard")
    counts = {
        "existing": len(existing),
        "cora": len(cora),
        "new": new,
        "already": len(cora) - new,
        "existingOnly": existing_only,
        "conflicts": conflicts,
        "totalAfter": len(rows),
    }
    return rows, counts


def merged_payload(existing_doc, cora_payload, period, start, end):
    existing_doc = existing_doc or {}
    rows, counts = merge_entries(existing_doc.get("statementEntries"),
                                 cora_payload.get("statementEntries"))
    totals = {"credit": 0, "debit": 0}
    for row in rows:
        kind = row.get("type")
        amount = row.get("amountCents")
        if kind not in totals or type(amount) is not int or amount < 0:
            raise ValueError("Invalid merged entry amount")
        totals[kind] += amount
    coverage_start = min(
        [start] + [v for v in [existing_doc.get("statementCoverageStart")]
                   if isinstance(v, str) and len(v) == 10])
    coverage_end = max(
        [end] + [v for v in [existing_doc.get("statementCoverageEnd")]
                 if isinstance(v, str) and len(v) == 10])
    payload = {
        "statementSchema": 2,
        "statementCoverageStart": coverage_start,
        "statementCoverageEnd": coverage_end,
        "statementEntries": rows,
        "statementTotalsCents": totals,
        "creditMatchCounts": dict(Counter(
            row.get("matchStatus", "unmatched")
            for row in rows if row.get("type") == "credit")),
        "statementUpdatedAt": (firestore.SERVER_TIMESTAMP
                               if firestore is not None else "SERVER_TIMESTAMP"),
        "statementBackfill": {"schema": 1, "period": period, **counts},
    }
    # Reconciliation from Cora is only valid when the union is exactly the
    # Cora set; with existing-only entries, keep whatever is already stored
    # instead of publishing a closing that does not cover the union.
    if counts["existingOnly"] == 0 and "reconciliation" in cora_payload:
        payload["reconciliation"] = cora_payload["reconciliation"]
    return payload, counts


def run_backfill(db, periods, mode, today, build_payload):
    """build_payload(period, start, end) -> Cora payload for that month.

    Phase 1 builds and validates every month; phase 2 (apply only) writes
    all months in one batch. Dry-run writes nothing.
    """
    if mode not in ("dry-run", "apply"):
        raise ValueError("Invalid mode")
    planned = []
    totals = Counter()
    for period in periods:
        start, end = month_bounds(period, today)
        cora_payload = build_payload(period, start, end)
        ref = db.collection("finance_admin").document(period)
        existing_doc = ref.get().to_dict() or {}
        payload, counts = merged_payload(existing_doc, cora_payload,
                                         period, start, end)
        planned.append((period, ref, payload))
        totals.update(counts)
        print("backfill", period, json.dumps(counts, sort_keys=True))
    summary = {"mode": mode, "months": len(periods), **dict(totals)}
    print("backfill_summary", json.dumps(summary, sort_keys=True))
    if totals.get("conflicts"):
        raise ValueError("Core-field conflicts; nothing written")
    if mode == "apply":
        batch = db.batch()
        for _period, ref, payload in planned:
            batch.set(ref, payload, merge=True)
        batch.commit()
        print("backfill_applied", json.dumps(
            {"months": len(planned), "new": totals.get("new", 0)},
            sort_keys=True))
    return summary


def _load_context(db, periods):
    """Same matching context sync_statement uses, settlements per period."""
    from zoneinfo import ZoneInfo
    fortaleza = ZoneInfo("America/Fortaleza")
    invoices = {}
    for snap in db.collection("cora_invoice_private").stream():
        doc = snap.to_dict() or {}
        if doc.get("id"):
            invoices[doc["id"]] = doc
    payers = {snap.id: ((snap.to_dict() or {}).get("name") or "")
              for snap in db.collection("cora_import_private").stream()}
    links, link_dates = {}, {}
    for snap in db.collection("unit_payer_links").stream():
        doc = snap.to_dict() or {}
        payer = doc.get("payer") or doc.get("payerKey") or doc.get("payerId")
        if payer:
            links.setdefault(payer, []).append(snap.id)
            stamp = doc.get("updatedAt")
            if isinstance(stamp, datetime) and stamp.tzinfo is not None:
                link_dates[snap.id] = stamp.astimezone(fortaleza).date().isoformat()
    attributions = {snap.id: snap.to_dict()
                    for snap in db.collection("statement_attributions").stream()}
    settlements = {}
    for period in periods:
        doc = db.collection("finance_admin").document(
            "direct_pix_404_" + period).get().to_dict()
        if doc and doc.get("status") == "paid" \
                and isinstance(doc.get("receiptKey"), str):
            settlements[doc["receiptKey"]] = doc
    return invoices, payers, links, link_dates, attributions, settlements


def main():
    from zoneinfo import ZoneInfo
    from google.cloud import firestore as fs
    from google.oauth2 import service_account
    from cora_client import CoraClient
    from statement_sync import build_statement

    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != "vinnas-del-mar-finance":
        raise ValueError("Wrong project")
    db = fs.Client(
        project=info["project_id"],
        credentials=service_account.Credentials.from_service_account_info(info))
    periods = period_list(
        os.environ.get("BACKFILL_FROM", MIN_PERIOD),
        os.environ.get("BACKFILL_TO", "2025-11"),
        os.environ.get("BACKFILL_EXTRA", "2026-12"))
    mode = os.environ.get("BACKFILL_MODE", "dry-run")
    today_env = os.environ.get("BACKFILL_TODAY", "").strip()
    today = (date.fromisoformat(today_env) if today_env
             else datetime.now(ZoneInfo("America/Fortaleza")).date())
    invoices, payers, links, link_dates, attributions, settlements = \
        _load_context(db, periods)
    client = CoraClient()

    def build_payload(period, start, end):
        return build_statement(client, start, end, invoices, payers, links,
                               link_dates, attributions, settlements)

    run_backfill(db, periods, mode, today, build_payload)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never log the exception message: the repo (and its logs) is
        # public and messages can embed bank/Firestore payloads.
        code = getattr(exc, "code", "")
        print("Backfill blocked:", type(exc).__name__, code if isinstance(code, int) else "")
        raise SystemExit(1) from None
