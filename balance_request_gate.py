"""Gate for the Cora balance sync.

Decides whether a run of the cora-balance workflow should actually call
the bank, based on the event that triggered the run and on the balance
refresh request written by the Vinas portal:

- workflow_dispatch or push: sync always (previous behaviour preserved).
- schedule: sync only when balance_refresh_requests/current has
  status == 'pending' and requestedAt is at most 24 hours old (and not
  implausibly in the future).
- any other event: do not sync.

Prints ``run=true`` or ``run=false`` and always exits 0 for a decision.
When $GITHUB_OUTPUT is set, also writes ``should_run=true|false`` and
``request_stamp=<isoformat of requestedAt, or empty>`` there, so the
workflow can skip the sync step and later mark exactly the request it
saw as done. The stamp is only emitted for a run that will sync: a
stale or future-dated request that is not synced gets an empty stamp,
so it can never be marked done without a sync. Configuration or
Firestore errors on the schedule path fail closed with a non-zero exit.

With --mark-done --request-stamp <stamp>, marks the request as done
after a successful sync only if the pending request is still the one
captured by the gate (same requestedAt, checked in a transaction).
A newer request written while the sync was running stays pending for
the next run instead of being clobbered. An empty stamp means the
gate saw no request, so nothing is marked. --mark-done without
--request-stamp is refused: there is no unconditional mark-done path,
because that is exactly what used to erase a request written during
the sync. Repeating --mark-done with the same stamp is idempotent:
an already-done request is left untouched (processedAt is not
rewritten). The service account used by the workflow bypasses
Firestore rules.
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
MAX_REQUEST_AGE = timedelta(hours=24)
# requestedAt is a server timestamp, so anything beyond a small clock
# skew in the future is not a real portal request. Without this bound
# a future-dated pending request would stay "fresh" forever and every
# scheduled run would call the bank again after a failure.
MAX_FUTURE_SKEW = timedelta(minutes=5)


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


def _canonical_stamp(stamp):
    """Return the canonical form of a stamp, or raise ValueError."""
    parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat()


def decide(event_name, db=None):
    """Return (should_sync, request_stamp) for this run.

    The stamp identifies the pending request this run is syncing for,
    and is empty whenever this run will not sync or saw no pending
    request, so mark-done with that stamp can never conclude a
    request this run did not serve.
    """
    if event_name in ("workflow_dispatch", "push"):
        # Capture the current request so mark-done cannot clobber a
        # newer one; a read failure must not block a manual sync. On
        # failure the stamp stays empty and mark-done marks nothing,
        # leaving any pending request for the next scheduled run.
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
    age = datetime.now(timezone.utc) - requested_at
    if age > MAX_REQUEST_AGE or age < -MAX_FUTURE_SKEW:
        return False, ""
    return True, _stamp(data)


def should_sync(event_name, db=None):
    """Return True when this run should call the bank."""
    return decide(event_name, db)[0]


def mark_done_result(db=None, stamp=None):
    """Mark the captured refresh request as processed.

    Returns one of:
    - "marked": this call concluded the captured pending request.
    - "already_done": the captured request was already done; nothing
      was rewritten (idempotent retry/re-execution).
    - "preserved_pending": a different request is pending (written
      during the sync); it stays pending for the next run.
    - "superseded": a different request is already done; nothing was
      rewritten.
    - "no_stamp": the gate captured no request; nothing is marked.
    - "missing": the request document is absent or in an unknown
      state; nothing is marked.

    ``stamp=None`` raises ValueError: marking done without the stamp
    captured by the gate is refused, with no unconditional fallback.
    A malformed stamp also raises ValueError before any write.
    """
    if stamp is None:
        raise ValueError(
            "request stamp is required; refusing to mark done "
            "without the stamp captured by the gate"
        )
    if not stamp:
        return "no_stamp"
    stamp = _canonical_stamp(stamp)
    db = db if db is not None else _client()
    ref = _request_ref(db)
    payload = {"status": "done", "processedAt": firestore.SERVER_TIMESTAMP}
    transaction = db.transaction()

    @firestore.transactional
    def _apply(txn):
        # Re-read inside the transaction: if a newer request landed
        # while the sync ran (or while this transaction retries after
        # contention), it is seen here and preserved.
        data = ref.get(transaction=txn).to_dict() or {}
        status = data.get("status")
        current_stamp = _stamp(data)
        if status == "pending" and current_stamp == stamp:
            txn.set(ref, payload, merge=True)
            return "marked"
        if status == "pending":
            return "preserved_pending"
        if status == "done" and current_stamp == stamp:
            return "already_done"
        if status == "done":
            return "superseded"
        return "missing"

    return _apply(transaction)


def mark_done(db=None, stamp=None):
    """Mark the captured request done; True only if this call did it.

    See mark_done_result for the full outcome set. ``stamp=None``
    raises ValueError instead of the old unconditional behaviour.
    """
    return mark_done_result(db=db, stamp=stamp) == "marked"


_MARK_DONE_MESSAGES = {
    "marked": "Balance refresh request marked done.",
    "already_done": "Balance refresh request already done; nothing rewritten.",
    "preserved_pending": "Newer balance refresh request preserved as pending.",
    "superseded": "A different balance refresh request is already done; "
    "nothing rewritten.",
    "no_stamp": "Gate captured no balance refresh request; nothing marked.",
    "missing": "No balance refresh request found; nothing marked.",
}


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
        "pending request is marked done. Required with --mark-done; "
        "pass an empty string when the gate captured no request.",
    )
    args = parser.parse_args(argv)
    if args.mark_done:
        if args.request_stamp is None:
            parser.error(
                "--mark-done requires --request-stamp with the stamp "
                "captured by the gate (empty string if none)"
            )
        try:
            result = mark_done_result(stamp=args.request_stamp)
        except ValueError as exc:
            # Malformed stamp: fail closed, pending request preserved
            # for the next run. No stamp value is echoed to the log.
            print("Refusing to mark done: " + str(exc), file=sys.stderr, flush=True)
            return 2
        print(_MARK_DONE_MESSAGES[result], flush=True)
        return 0
    event = args.event or os.environ.get("GITHUB_EVENT_NAME", "")
    sync, stamp = decide(event)
    _emit(sync, stamp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
