"""Populate residents/{unit}.cpf from Cora boletos (explicit owner request).

Washington explicitly asked (2026-12-28) for the full CPF of every unit in
the resident registry (ficha cadastral), after being warned this reverses
the earlier no-plaintext-CPF decision. This one-off tool does exactly that
and nothing else:

  * For each of the 22 units, read unit_payer_links/{unit}.payer (HMAC key).
  * Find a cora_invoice_private boleto with that payer, fetch its detail
    from the Cora API, and read customer.document.identity transiently.
  * Only accept the document if document_key(digits) == payer (proves it is
    the linked payer) and the CPF check digits validate.
  * Write residents/{unit}.cpf (digits) and, if responsible is empty, the
    payer name from cora_import_private. Existing fields are preserved;
    a missing ficha is created with schema defaults.
  * Units without a link, with a shared payer, or without a usable boleto
    are reported by unit/status only -- never guessed. Sole exception,
    explicitly authorized 2026-12-28: units 401 and 501 share one payer
    and both fichas receive that payer's CPF, but only after validating
    the payer's name contains the token Michael (name itself is never logged).

Logs print ONLY unit, status and counts. CPFs and names are never printed,
logged or stored anywhere except residents/{unit}.cpf itself.

DRY-RUN IS THE DEFAULT. Pass --apply --yes to write. In dry-run the Cora
API is still queried so counts reflect real, validated documents.

Requires FIREBASE_SERVICE_ACCOUNT (project vinnas-del-mar-finance),
CPF_PEPPER and the Cora credentials used by cora_client.CoraClient.
"""

import argparse
import json
import os
import sys
import time
import unicodedata
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from document_hash import document_key  # noqa: E402

PROJECT_ID = "vinnas-del-mar-finance"
UNITS = [str(u) for u in (
    101, 102, 103, 104, 201, 202, 203, 204, 301, 302, 303, 304,
    401, 402, 403, 404, 501, 502, 503, 504, 601, 602,
)]
# Authorized shared-payer pair: both units get the shared payer's CPF,
# only if the payer's name contains the token Michael.
SHARED_PAIR = frozenset(("401", "501"))
SHARED_NAME_TOKEN = "michael"


def _name_contains_token(name, expected):
    if not isinstance(name, str):
        return False
    for token in name.strip().split():
        normalized = unicodedata.normalize("NFKD", token)
        normalized = "".join(
            ch for ch in normalized if not unicodedata.combining(ch))
        if normalized.casefold() == expected:
            return True
    return False


def valid_cpf(digits):
    """True for an 11-digit CPF with correct check digits."""
    if len(digits) != 11 or len(set(digits)) == 1:
        return False
    for size in (9, 10):
        total = sum(int(digits[i]) * (size + 1 - i) for i in range(size))
        check = (total * 10) % 11
        if check == 10:
            check = 0
        if check != int(digits[size]):
            return False
    return True


def _retry(fn, *args):
    for attempt in range(5):
        try:
            time.sleep(2)
            return fn(*args)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 4:
                raise
            header = error.headers.get("Retry-After", "") if error.headers else ""
            delay = int(header) if header.isdigit() else 30
            if delay > 300:
                raise
            time.sleep(max(5, delay))


def _invoice_ids(db, payer, limit=5):
    ids = []
    query = db.collection("cora_invoice_private").where("payer", "==", payer)
    for snap in query.stream():
        invoice_id = (snap.to_dict() or {}).get("id")
        if isinstance(invoice_id, str) and invoice_id:
            ids.append(invoice_id)
            if len(ids) >= limit:
                break
    return ids


def _fetch_document(client, invoice_ids, payer):
    """Return (digits, status, payer_name); name is for validation only."""
    saw_document = False
    for invoice_id in invoice_ids:
        try:
            detail = _retry(client.invoice_details, invoice_id)
        except HTTPError as error:
            if error.code in (404, 410):
                continue
            raise
        if not isinstance(detail, dict) or detail.get("id") != invoice_id:
            continue
        customer = detail.get("customer") or {}
        document = customer.get("document") or {}
        identity = document.get("identity", "") if isinstance(document, dict) else ""
        digits = "".join(ch for ch in str(identity) if ch.isdigit())
        if not digits:
            continue
        saw_document = True
        if len(digits) == 14:
            return None, "cnpj_not_cpf", None
        if len(digits) != 11 or not valid_cpf(digits):
            return None, "invalid_cpf", None
        if document_key(digits) != payer:
            return None, "payer_mismatch", None
        name = customer.get("name") if isinstance(customer, dict) else None
        return digits, "ok", name if isinstance(name, str) else None
    return None, ("no_document_in_boleto" if saw_document else "boleto_not_found"), None


def run(db, client, apply=False):
    """Process all units; return {unit: status}. Never logs CPF/name."""
    from google.cloud import firestore

    links = {}
    for unit in UNITS:
        snap = db.collection("unit_payer_links").document(unit).get()
        payer = (snap.to_dict() or {}).get("payer") if snap.exists else None
        links[unit] = payer if isinstance(payer, str) and payer else None

    payer_units = {}
    for unit, payer in links.items():
        if payer:
            payer_units.setdefault(payer, []).append(unit)

    results = {}
    for unit in UNITS:
        payer = links[unit]
        if not payer:
            results[unit] = "no_link"
            continue
        shared = len(payer_units[payer]) > 1
        if shared and not (unit in SHARED_PAIR
                           and set(payer_units[payer]) == SHARED_PAIR):
            results[unit] = "shared_payer_needs_review"
            continue
        invoice_ids = _invoice_ids(db, payer)
        if not invoice_ids:
            results[unit] = "no_boleto"
            continue
        digits, status, payer_name = _fetch_document(client, invoice_ids, payer)
        if digits is None:
            results[unit] = status
            continue
        if shared:
            # Validate name token Michael via boleto detail, falling back
            # to the imported payer name; never log either name.
            if not _name_contains_token(payer_name, SHARED_NAME_TOKEN):
                imported = db.collection("cora_import_private").document(payer).get()
                imported_name = (imported.to_dict() or {}).get("name") \
                    if imported.exists else None
                if not _name_contains_token(imported_name, SHARED_NAME_TOKEN):
                    results[unit] = "shared_payer_name_mismatch"
                    continue
        if not apply:
            results[unit] = "would_write"
            continue
        ref = db.collection("residents").document(unit)
        snap = ref.get()
        current = snap.to_dict() or {}
        update = {"cpf": digits, "updatedAt": firestore.SERVER_TIMESTAMP}
        if not str(current.get("responsible") or "").strip():
            imported = db.collection("cora_import_private").document(payer).get()
            name = (imported.to_dict() or {}).get("name") if imported.exists else None
            if isinstance(name, str) and name.strip():
                update["responsible"] = name.strip()
        if snap.exists:
            ref.set(update, merge=True)
        else:
            ref.set({
                "owner": update.get("responsible", ""),
                "responsible": update.get("responsible", ""),
                "phone": "", "email": "",
                "occupation": "Não informado", "count": 0, "start": "",
                "updatedBy": "cora-boleto-import",
                **update,
            })
        results[unit] = "written"
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="write to Firestore")
    parser.add_argument("--yes", action="store_true", help="confirm production write")
    args = parser.parse_args()
    if args.apply and not args.yes:
        raise SystemExit("Refusing to write without --apply --yes")

    from google.cloud import firestore
    from google.oauth2 import service_account

    from cora_client import CoraClient

    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != PROJECT_ID:
        raise ValueError("Wrong project")
    db = firestore.Client(
        project=info["project_id"],
        credentials=service_account.Credentials.from_service_account_info(info),
    )
    results = run(db, CoraClient(), apply=args.apply)
    counts = {}
    for unit in UNITS:
        status = results[unit]
        counts[status] = counts.get(status, 0) + 1
        print(unit, status, flush=True)
    print("mode", "apply" if args.apply else "dry-run")
    for status in sorted(counts):
        print("count", status, counts[status])


if __name__ == "__main__":
    main()
