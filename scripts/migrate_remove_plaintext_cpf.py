"""One-off migration: re-key document identifiers to HMAC and drop plaintext CPF/CNPJ.

!!! READ BEFORE RUNNING -- THIS TOUCHES PRODUCTION DATA !!!
  * NEVER run this without a verified Firestore backup/export first.
  * NEVER run it before the CPF_PEPPER secret exists and the new code
    (HMAC document keys) is deployed -- otherwise the new keys cannot be
    recomputed and links between collections will break.
  * DRY-RUN IS THE DEFAULT: the script only prints what it would do.
    Pass --apply --yes to actually write, and only after the backup.
  * After a successful run, re-keyed documents cannot be matched to the
    old plain SHA-256 keys anymore; old exports/backups still contain
    plaintext documents and must be handled separately.

What it does, per collection (project vinnas-del-mar-finance only):
  1. cora_import_private: for each payer doc that still has a plaintext
     "document" field, derive the new HMAC key, create the new doc with
     {name, suggestedUnit, source, status, importedAt} (NO document,
     e-mail or phone), delete the old doc, and update every reference to
     the old key in unit_payer_links ("payer") and cora_invoice_private
     ("payer").
  2. residents: replace "cpf" with "cpfKey" (HMAC) and delete "cpf".
  3. registration_claims: replace "cpf" with "cpfKey" and delete "cpf".

Run from the repository root:
  python scripts/migrate_remove_plaintext_cpf.py            # dry-run
  python scripts/migrate_remove_plaintext_cpf.py --apply --yes
Requires: CPF_PEPPER set in the environment (or --pepper for a local
test project only), plus GOOGLE_APPLICATION_CREDENTIALS or a
FIREBASE_SERVICE_ACCOUNT pointing at vinnas-del-mar-finance.
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from document_hash import document_key  # noqa: E402

PROJECT_ID = "vinnas-del-mar-finance"


def _plan():
    return {"create": [], "update": [], "delete": []}


def _show(plan, title):
    print(f"\n## {title}")
    for action, items in plan.items():
        print(f"  {action}: {len(items)}")
        for item in items[:20]:
            print(f"    - {item}")
        if len(items) > 20:
            print(f"    ... and {len(items) - 20} more")


def collect_plan(db):
    """Read-only: build the full migration plan without writing."""
    plan = _plan()
    key_map = {}  # old SHA-256 key -> new HMAC key

    for snap in db.collection("cora_import_private").stream():
        data = snap.to_dict() or {}
        digits = "".join(ch for ch in str(data.get("document") or "") if ch.isdigit())
        if not digits:
            continue  # already migrated (no plaintext document left)
        new_key = document_key(digits)
        if new_key is None:
            plan["update"].append(f"cora_import_private/{snap.id}: UNUSABLE document, needs manual review")
            continue
        key_map[snap.id] = new_key
        if new_key == snap.id:
            plan["update"].append(f"cora_import_private/{snap.id}: already HMAC, drop plaintext fields only")
        else:
            plan["create"].append(
                f"cora_import_private/{new_key} from {snap.id} (name only; drop document/email/phone)")
            plan["delete"].append(f"cora_import_private/{snap.id} (old SHA-256 id)")
        for coll, field in (("unit_payer_links", "payer"), ("cora_invoice_private", "payer")):
            for ref in db.collection(coll).where(field, "==", snap.id).stream():
                plan["update"].append(f"{coll}/{ref.id}: {field} {snap.id} -> {new_key}")

    for snap in db.collection("residents").stream():
        data = snap.to_dict() or {}
        if data.get("cpf") and not data.get("cpfKey"):
            plan["update"].append(f"residents/{snap.id}: cpf -> cpfKey, delete plaintext cpf")
        elif data.get("cpf"):
            plan["update"].append(f"residents/{snap.id}: delete plaintext cpf (cpfKey already present)")

    for snap in db.collection("registration_claims").stream():
        data = snap.to_dict() or {}
        if data.get("cpf") and not data.get("cpfKey"):
            plan["update"].append(f"registration_claims/{snap.id}: cpf -> cpfKey, delete plaintext cpf")
        elif data.get("cpf"):
            plan["update"].append(f"registration_claims/{snap.id}: delete plaintext cpf (cpfKey already present)")

    return plan, key_map


def apply_plan(db, plan, key_map):
    """Apply the plan in batches of at most 400 writes."""
    from google.cloud import firestore as firestore_module

    ops = []

    for snap in db.collection("cora_import_private").stream():
        data = snap.to_dict() or {}
        digits = "".join(ch for ch in str(data.get("document") or "") if ch.isdigit())
        if not digits:
            continue
        new_key = key_map.get(snap.id)
        if not new_key:
            continue
        new_data = {
            "name": data.get("name", ""),
            "suggestedUnit": data.get("suggestedUnit"),
            "source": data.get("source", "cora"),
            "status": data.get("status", "pending_review"),
            "importedAt": data.get("importedAt"),
        }
        ops.append(("set", db.collection("cora_import_private").document(new_key), new_data))
        if new_key != snap.id:
            ops.append(("delete", snap.reference, None))
        for coll, field in (("unit_payer_links", "payer"), ("cora_invoice_private", "payer")):
            for ref in db.collection(coll).where(field, "==", snap.id).stream():
                ops.append(("update", ref.reference, {field: new_key}))

    for coll in ("residents", "registration_claims"):
        for snap in db.collection(coll).stream():
            data = snap.to_dict() or {}
            if not data.get("cpf"):
                continue
            update = {"cpf": firestore_module.DELETE_FIELD}
            if not data.get("cpfKey"):
                key = document_key(data["cpf"])
                if key:
                    update["cpfKey"] = key
            ops.append(("update", snap.reference, update))

    for i in range(0, len(ops), 400):
        batch = db.batch()
        for kind, ref, payload in ops[i:i + 400]:
            if kind == "set":
                batch.set(ref, payload)
            elif kind == "update":
                batch.update(ref, payload)
            elif kind == "delete":
                batch.delete(ref)
        batch.commit()
        print(f"Committed batch of {min(400, len(ops) - i)} writes")
    print(f"Done: {len(ops)} writes applied.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Actually write (default is dry-run).")
    parser.add_argument("--yes", action="store_true", help="Confirm you have a backup and the pepper is set.")
    parser.add_argument("--pepper", help="Pepper override (local test projects ONLY, never production).")
    args = parser.parse_args(argv)

    if args.pepper:
        os.environ["CPF_PEPPER"] = args.pepper
    try:
        document_key("52998224725")
    except RuntimeError as exc:
        print(f"ABORTED: {exc}")
        return 1

    if args.apply and not args.yes:
        print("ABORTED: --apply requires --yes (confirm you have a verified backup first).")
        return 1

    import firebase_admin
    from firebase_admin import credentials, firestore

    service_account = os.environ.get("FIREBASE_SERVICE_ACCOUNT")
    if service_account:
        import json
        info = json.loads(service_account)
        if info.get("project_id") != PROJECT_ID:
            print(f"ABORTED: refusing to run against project {info.get('project_id')!r} (expected {PROJECT_ID}).")
            return 1
        firebase_admin.initialize_app(credentials.Certificate(info))
    else:
        firebase_admin.initialize_app()
    db = firestore.client()
    if db.project != PROJECT_ID:
        print(f"ABORTED: refusing to run against project {db.project!r} (expected {PROJECT_ID}).")
        return 1

    plan, key_map = collect_plan(db)
    _show(plan, "Migration plan (dry-run)" if not args.apply else "Applying migration")
    total = sum(len(v) for v in plan.values())
    if total == 0:
        print("\nNothing to migrate.")
        return 0
    if not args.apply:
        print("\nDry-run only: nothing was written.")
        print("To apply after a verified backup: python scripts/migrate_remove_plaintext_cpf.py --apply --yes")
        return 0
    apply_plan(db, plan, key_map)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
