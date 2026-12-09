"""Gate for the Cora balance sync.

Decides whether a run of the cora-balance workflow should actually call
the bank, based on the event that triggered the run and on the balance
refresh request written by the Vinas portal:

- workflow_dispatch or push: sync always (previous behaviour preserved).
- schedule: sync only when balance_refresh_requests/current has
  status == 'pending' and requestedAt is less than 30 minutes old.
- any other event: do not sync.

With --mark-done, marks the request as done after a successful sync.
The service account used by the workflow bypasses Firestore rules.
"""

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
    now = datetime.now(timezone.utc)
    return now - requested_at <= MAX_REQUEST_AGE


def mark_done(db=None):
    """Mark the refresh request as processed after a successful sync."""
    db = db if db is not None else _client()
    db.collection(REQUEST_COLLECTION).document(REQUEST_DOCUMENT).set(
        {"status": "done", "processedAt": firestore.SERVER_TIMESTAMP}, merge=True
    )


def main(argv):
    if "--mark-done" in argv:
        mark_done()
        print("Balance refresh request marked done.", flush=True)
        return 0
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    sync = should_sync(event_name)
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a") as f:
            f.write("run_sync=" + ("true" if sync else "false") + "\n")
    print(
        "Balance sync requested: event=" + event_name + " run_sync=" + str(sync),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
