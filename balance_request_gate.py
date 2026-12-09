"""Gate for the Cora balance sync.

Decides whether a run of the cora-balance workflow should actually call
the bank, based on the event that triggered the run and on the balance
refresh request written by the Vinas portal:

- workflow_dispatch or push: sync always (previous behaviour preserved).
- schedule: sync only when balance_refresh_requests/current has
  status == 'pending' and requestedAt is less than 30 minutes old.
- any other event: do not sync.

Prints ``run=true`` or ``run=false`` and always exits 0 for a decision.
When $GITHUB_OUTPUT is set, also writes ``should_run=true|false`` there,
so the workflow can skip the sync step. Configuration or Firestore
errors fail closed with a non-zero exit.

With --mark-done, marks the request as done after a successful sync.
The service account used by the workflow bypasses Firestore rules.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

from google.oauth2 import service_account
from google.cloud import firestore

PROJECT_ID = "vinnas-del-mar-finance"
REQUEST_COLLECTION = "balance_refresh_requests"
REQUEST_DOCUMENT = "current"
MAX_REQUEST_AGE = timedelta(minutes=30)


def _client():
    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != PROJECT_ID:
        raise ValueError("Wrong project")
    return firestore.Client(
        project=info["project_id"],
        credentials=service_account.Credentials.from_service_account_info(info),
    )


def should_sync(event_name, db=None):
    """Return True when this run should call the bank."""
    if event_name in ("workflow_dispatch", "push"):
        return True
    if event_name != "schedule":
        return False
    db = db if db is not None else _client()
    data = db.collection(REQUEST_COLLECTION).document(REQUEST_DOCUMENT).get().to_dict() or {}
    if data.get("status") != "pending":
        return False
    requested_at = data.get("requestedAt")
    if requested_at is None:
        return False
    if requested_at.tzinfo is None:
        requested_at = requested_at.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    return now - requested_at <= MAX_REQUEST_AGE


def mark_done(db=None):
    """Mark the refresh request as processed after a successful sync."""
    db = db if db is not None else _client()
    db.collection(REQUEST_COLLECTION).document(REQUEST_DOCUMENT).set(
        {"status": "done", "processedAt": firestore.SERVER_TIMESTAMP}, merge=True
    )


def _emit(sync):
    result = "run=" + ("true" if sync else "false")
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            f.write("should_run=" + ("true" if sync else "false") + "\n")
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
    args = parser.parse_args(argv)
    if args.mark_done:
        mark_done()
        print("Balance refresh request marked done.", flush=True)
        return 0
    event = args.event or os.environ.get("GITHUB_EVENT_NAME", "")
    _emit(should_sync(event))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
