"""Gate for the Cora balance sync.

Decides whether a run of the cora-balance workflow should actually call
the bank, based on the event that triggered the run and on the balance
refresh request written by the Vinas portal:

- workflow_dispatch or push: sync always (previous behaviour preserved).
- schedule: sync only when balance_refresh_requests/current has
  status == 'pending' and requestedAt is at most 24 hours old.
- any other event: do not sync.

Prints ``run=true`` or ``run=false`` and always exits 0 for a decision.
When $GITHUB_OUTPUT is set, also writes ``should_run=true|false`` and
``request_stamp=<isoformat of requestedAt, or empty>`` there, so the
workflow can skip the sync step and later mark exactly the request it
saw as done. Configuration or Firestore errors on the schedule path
fail closed with a non-zero exit.

With --mark-done --request-stamp <stamp>, marks the request as done
after a successful sync only if the pending request is still the one
captured by the gate (same requestedAt, checked in a transaction).
A newer request written while the sync was running stays pending for
the next run instead of being clobbered. An empty stamp means the
gate saw no request, so nothing is marked. Without --request-stamp
(legacy callers) the request is marked unconditionally.
The service account used by the workflow bypasses Firestore rules.
"""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone

from google.oauth2 import service_account
from google.cloud import firestore

PROJECT_ID = "vinnas-del-mar-finance"
REQUEST_COLLECTION = "balance_refresh_requests"
REQUEST_DOCUMENT = "current"
MAX_REQUEST_AGE = timedelta(hours=24)


def _client():
    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != PROJECT_ID:
        raise ValueError("Wrong project")
    return firestore.Client(
        project=info["project_id"],
        credentials=service_account.Credentials.from_service_account_info(info),
    )


def _request_ref(db):
    return db.collection(REQUEST_COLLECTION).document(REQUEST_DOCUMENT)


def _stamp(data):
    requested_at = (data or {}).get("requestedAt")
    if not isinstance(requested_at, datetime):
        return ""
    if requested_at.tzinfo is None:
        requested_at = requested_at.replace(tzinfo=timezone.utc)
    return requested_at.astimezone(timezone.utc).isoformat()


def decide(event_name, db=None):
    """Return (should_sync, request_stamp) for this run."""
    if event_name in ("workflow_dispatch", "push"):
        # Capture the current request so mark-done cannot clobber a
        # newer one; a read failure must not block a manual sync.
        try:
            db = db if db is not None else _client()
            data = _request_ref(db).get().to_dict() or {}
            stamp = _stamp(data) if data.get("status") == "pending" else ""
        except Exception:
            stamp = ""
        return True, stamp
    if event_name != "schedule":
        return False, ""
    db = db if db is not None else _client()
    data = _request_ref(db).get().to_dict() or {}
    if data.get("status") != "pending":
        return False, ""
    requested_at = data.get("requestedAt")
    if not isinstance(requested_at, datetime):
        return False, ""
    if requested_at.tzinfo is None:
        requested_at = requested_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    return now - requested_at <= MAX_REQUEST_AGE, _stamp(data)


def should_sync(event_name, db=None):
    """Return True when this run should call the bank."""
    return decide(event_name, db)[0]


def mark_done(db=None, stamp=None):
    """Mark the captured refresh request as processed.

    Returns True when a request was marked done. With a stamp, only
    the still-pending request with that exact requestedAt is marked;
    a newer pending request is preserved. An empty stamp marks
    nothing. ``stamp=None`` keeps the legacy unconditional behaviour.
    """
    db = db if db is not None else _client()
    ref = _request_ref(db)
    payload = {"status": "done", "processedAt": firestore.SERVER_TIMESTAMP}
    if stamp is None:
        ref.set(payload, merge=True)
        return True
    if not stamp:
        return False
    transaction = db.transaction()

    @firestore.transactional
    def _apply(txn):
        data = ref.get(transaction=txn).to_dict() or {}
        if data.get("status") != "pending" or _stamp(data) != stamp:
            return False
        txn.set(ref, payload, merge=True)
        return True

    return _apply(transaction)


def _emit(sync, stamp=""):
    result = "run=" + ("true" if sync else "false")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        # Stamp is an isoformat timestamp produced by _stamp, never
        # arbitrary text, so it cannot inject extra output lines.
        with open(output, "a") as f:
            f.write("should_run=" + ("true" if sync else "false") + "\n")
            f.write("request_stamp=" + stamp + "\n")
    print(result, flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Decide whether the Cora balance sync should run."
    )
    parser.add_argument(
        "--event",
        default=None,
        choices=["schedule", "workflow_dispatch", "push"],
        help="GitHub event that triggered the workflow "
        "(default: $GITHUB_EVENT_NAME).",
    )
    parser.add_argument(
        "--mark-done",
        action="store_true",
        help="Mark the refresh request as done and exit.",
    )
    parser.add_argument(
        "--request-stamp",
        default=None,
        help="requestedAt stamp captured by the gate; only that exact "
        "pending request is marked done.",
    )
    args = parser.parse_args(argv)
    if args.mark_done:
        if mark_done(stamp=args.request_stamp):
            print("Balance refresh request marked done.", flush=True)
        else:
            print("Newer balance refresh request preserved.", flush=True)
        return 0
    event = args.event or os.environ.get("GITHUB_EVENT_NAME", "")
    sync, stamp = decide(event)
    _emit(sync, stamp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
