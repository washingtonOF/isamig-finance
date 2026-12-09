"""Read-only Firestore backup to local JSON files.

!!! READ BEFORE RUNNING -- THIS READS PRODUCTION DATA !!!
  * READ-ONLY: this script never writes to or deletes anything in
    Firestore. It only reads documents and writes local JSON files
    under the output directory (default: backup/).
  * The JSON files are a FULL copy of the data, including any plaintext
    CPF/CNPJ, e-mail and phone values still stored in Firestore.
    Handle the output directory as sensitive data: do NOT commit it,
    do NOT upload it anywhere, and delete it securely after the
    migration is verified.
  * Project is locked to vinnas-del-mar-finance (fail-closed): the
    script refuses to run against any other project.
  * The log prints ONLY collection names and document counts. It never
    prints document values, CPFs, e-mails or phone numbers.
  * NO streaming reads: this script deliberately avoids
    collection.stream() (RunQuery streaming RPC). With firebase-admin
    7.x the streaming path crashes with
    "ABORTED: '_UnaryStreamMultiCallable' object has no attribute
    '_retry'". All reads use unary calls instead: list_documents()
    (ListDocuments) and doc_ref.get() (GetDocument).

Run from the repository root:
  python scripts/firestore_json_backup.py [--out-dir backup]
Requires: FIREBASE_SERVICE_ACCOUNT (service-account JSON) or
GOOGLE_APPLICATION_CREDENTIALS pointing at vinnas-del-mar-finance.

Output: one JSON file per top-level collection, backup/<collection>.json,
each document as {"id": ..., "data": {...}, "subcollections": {...}}.
"""

import argparse
import base64
import datetime
import json
import math
import os
import sys

PROJECT_ID = "vinnas-del-mar-finance"


def _to_jsonable(value):
    """Convert a Firestore value to something json.dump can serialize.

    Only used for file contents, never for log output.
    """
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes_b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, (list, tuple)):
        return [_to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    # GeoPoint: latitude/longitude attributes.
    if hasattr(value, "latitude") and hasattr(value, "longitude"):
        return {"__geopoint__": [value.latitude, value.longitude]}
    # DocumentReference: keep the path, not the object.
    if hasattr(value, "path") and hasattr(value, "parent"):
        return {"__ref__": value.path}
    # Protobuf Timestamp (has ToDatetime) and anything datetime-like.
    to_datetime = getattr(value, "ToDatetime", None)
    if callable(to_datetime):
        return to_datetime().isoformat()
    return str(value)


def _dump_document(doc_ref):
    """Read one document plus all of its subcollections (read-only)."""
    snapshot = doc_ref.get()
    data = snapshot.to_dict() or {}
    subcollections = {}
    for sub in doc_ref.collections():
        subcollections[sub.id] = [
            _dump_document(child.reference) for child in sub.list_documents()
        ]
    return {"id": doc_ref.id, "data": _to_jsonable(data), "subcollections": subcollections}


def _count_documents(documents):
    total = 0
    for doc in documents:
        total += 1
        for subdocs in doc["subcollections"].values():
            total += _count_documents(subdocs)
    return total


def _connect():
    """Authenticate and return a Firestore client locked to PROJECT_ID."""
    import firebase_admin
    from firebase_admin import credentials, firestore

    service_account = os.environ.get("FIREBASE_SERVICE_ACCOUNT")
    if service_account:
        info = json.loads(service_account)
        if info.get("project_id") != PROJECT_ID:
            raise RuntimeError(
                "refusing to run against project %r (expected %r)"
                % (info.get("project_id"), PROJECT_ID)
            )
        firebase_admin.initialize_app(credentials.Certificate(info))
    else:
        # GOOGLE_APPLICATION_CREDENTIALS or the default credentials chain.
        firebase_admin.initialize_app()
    db = firestore.client()
    if db.project != PROJECT_ID:
        raise RuntimeError(
            "refusing to run against project %r (expected %r)"
            % (db.project, PROJECT_ID)
        )
    return db


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        default="backup",
        help="Directory for the JSON files (default: backup).",
    )
    args = parser.parse_args(argv)

    try:
        db = _connect()
        os.makedirs(args.out_dir, exist_ok=True)

        total_documents = 0
        for collection in db.collections():
            documents = [
                _dump_document(doc.reference) for doc in collection.list_documents()
            ]
            count = _count_documents(documents)
            total_documents += count
            out_path = os.path.join(args.out_dir, "%s.json" % collection.id)
            with open(out_path, "w", encoding="utf-8") as fh:
                json.dump(
                    {"collection": collection.id, "documents": documents},
                    fh,
                    ensure_ascii=False,
                    indent=2,
                )
            # Log: collection name and counts only, never document values.
            print("  %s: %d documents" % (collection.id, count))

        print("Backup complete: %d documents in project %s." % (total_documents, PROJECT_ID))
        print("Files written to %s/ (one JSON file per top-level collection)." % args.out_dir)
        return 0
    except Exception as exc:  # fail-closed: any error aborts with non-zero exit
        print("ABORTED: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
