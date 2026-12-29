"""Populate residents/{unit}.phone from WhatsApp group contacts (owner request).

Washington sent a screenshot of the Vinnas WhatsApp group members on
2026-12-28 and asked for those numbers to go into the resident registry
(ficha cadastral). The repository is PUBLIC, so the contacts never live in
code: they arrive only through the WHATSAPP_CONTACTS_JSON Actions secret
(JSON list of {"name": ..., "phone": ..., "unit": ...?}) and are never
printed. Logs show ONLY unit/contact-index, status and counts.

Matching is conservative -- a phone is written only when the contact maps
to exactly one unit, unambiguously:

  * explicit unit in the contact (e.g. "Sacha Ap. 602" -> unit 602), or
  * contact name tokens match responsible/owner of exactly one unit:
    full-name token subset, unique first name, or unique surname;
    diminutive/variant first names (Miltinho~Milton, Simonee~Simone) only
    when the surname also matches or the variant candidate is unique, and
    flagged would_write_variant so the dry-run can be eyeballed first.
  * generic labels (Personal, COND VINNAS, religious phrases) never match.
  * unnamed contacts are skipped; contacts without a visible number are
    reported, not guessed.
  * an existing different phone is never overwritten
    (existing_phone_differs); the same phone is already_set. The only
    exception is a unit explicitly named in --overwrite-units (owner
    authorized that specific replacement), flagged would_write_overwrite.
  * two contacts resolving to the same unit with different phones are
    both skipped (ambiguous_unit).

Phones are normalized to digits: Brazilian numbers drop the 55 country
code and legacy 8-digit mobiles gain the leading 9 (DDD + 9XXXXXXXX);
foreign numbers keep full international digits.

DRY-RUN IS THE DEFAULT. Pass --apply --yes to write. Requires
FIREBASE_SERVICE_ACCOUNT (project vinnas-del-mar-finance) and
WHATSAPP_CONTACTS_JSON.
"""

import argparse
import json
import os
import re
import sys
import unicodedata

PROJECT_ID = "vinnas-del-mar-finance"
UNITS = [str(u) for u in (
    101, 102, 103, 104, 201, 202, 203, 204, 301, 302, 303, 304,
    401, 402, 403, 404, 501, 502, 503, 504, 601, 602,
)]
# Words that are labels, not names; stripped before matching.
GENERIC = {"personal", "cond", "vinnas", "vinnasdelmar", "ap", "apto",
           "apartamento", "deus", "fiel", "jesus", "cristo"}
STOP = {"de", "da", "do", "das", "dos", "e"}


def tokens(name):
    if not isinstance(name, str):
        return []
    norm = unicodedata.normalize("NFKD", name)
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    out = []
    for tok in re.split(r"[^a-zA-Z]+", norm.casefold()):
        if tok and tok not in STOP and tok not in GENERIC and len(tok) > 1:
            out.append(tok)
    return out


def normalize_phone(raw):
    """Digits only; BR without 55, legacy mobile gains 9. None if invalid."""
    if not isinstance(raw, str):
        return None
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("55") and len(digits) in (12, 13):
        digits = digits[2:]
    if len(digits) == 10:  # DDD + 8-digit subscriber
        sub = digits[2:]
        if sub[0] in "6789":  # legacy mobile
            digits = digits[:2] + "9" + sub
    if not 10 <= len(digits) <= 13:
        return None
    return digits


def _variant(a, b):
    """Diminutive/variant first-name relation (miltinho~milton, simonee~simone)."""
    if a == b:
        return False
    short, long = (a, b) if len(a) <= len(b) else (b, a)
    if long.startswith(short) and len(long) - len(short) <= 2:
        return True
    # diminutive: miltinho -> milt + inho, candidate milton shares stem milt
    for suffix in ("inho", "inha", "zinho", "zinha"):
        if a.endswith(suffix) and b.startswith(a[: -len(suffix)]):
            return True
        if b.endswith(suffix) and a.startswith(b[: -len(suffix)]):
            return True
    return False


def match_contact(contact, residents):
    """Return (unit, kind) or (None, status). residents: unit -> [names]."""
    unit = str(contact.get("unit") or "").strip()
    if unit:
        return (unit, "explicit") if unit in UNITS else (None, "bad_unit")
    ct = tokens(contact.get("name"))
    if not ct:
        return None, "unnamed_skip"
    # candidate units by exact token relations
    exact, variant = {}, {}
    for u, names in residents.items():
        for name in names:
            rt = tokens(name)
            if not rt:
                continue
            if set(ct) <= set(rt) or set(rt) <= set(ct):
                exact[u] = "full_name"
            elif ct[0] == rt[0] and len(ct) == 1:
                exact.setdefault(u, "first_name")
            elif len(ct) == 1 and ct[0] in rt[1:]:
                exact.setdefault(u, "surname")
            elif ct[-1] == rt[-1] and len(ct) > 1 and _variant(ct[0], rt[0]):
                variant[u] = "variant_surname"
            elif len(ct) == 1 and _variant(ct[0], rt[0]):
                variant.setdefault(u, "variant_first_name")
    # full-name matches outrank partial ones
    full = {u: k for u, k in exact.items() if k == "full_name"}
    pool = full or exact or variant
    if len(pool) == 1:
        u, kind = next(iter(pool.items()))
        return u, kind
    if len(pool) > 1:
        return None, "ambiguous_name"
    return None, "no_match"


def plan(contacts, residents, existing_phones, present=None,
         overwrite_units=frozenset()):
    """Return list of (label, status, unit, phone). Label never has PII."""
    rows, by_unit = [], {}
    for i, contact in enumerate(contacts, 1):
        phone = normalize_phone(contact.get("phone"))
        if not tokens(contact.get("name")) and not contact.get("unit"):
            label = (contact.get("name") or "").strip()
            status = "unmatchable_label" if label and not label[0].isdigit() \
                and "+" not in label else "unnamed_skip"
            rows.append((f"contact{i}", status, None, None))
            continue
        if phone is None:
            unit, _ = match_contact(contact, residents)
            rows.append((unit or f"contact{i}", "no_phone_visible", unit, None))
            continue
        unit, kind = match_contact(contact, residents)
        if unit is None:
            rows.append((f"contact{i}", kind, None, None))
            continue
        by_unit.setdefault(unit, []).append((i, kind, phone))
    for unit, hits in by_unit.items():
        phones = {p for _, _, p in hits}
        for i, kind, phone in hits:
            if len(phones) > 1:
                rows.append((unit, "ambiguous_unit", unit, None))
            elif present is not None and unit not in present:
                rows.append((unit, "no_ficha", unit, None))
            elif existing_phones.get(unit) == phone:
                rows.append((unit, "already_set", unit, None))
            elif existing_phones.get(unit) and unit in overwrite_units:
                rows.append((unit, "would_write_overwrite", unit, phone))
            elif existing_phones.get(unit):
                rows.append((unit, "existing_phone_differs", unit, None))
            else:
                status = ("would_write_variant" if kind.startswith("variant")
                          else "would_write")
                rows.append((unit, status, unit, phone))
    return sorted(rows, key=lambda r: (r[0], r[1]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--overwrite-units", default="",
                    help="comma-separated units whose existing different "
                         "phone may be replaced (explicit owner approval)")
    args = ap.parse_args()
    overwrite = frozenset(u.strip() for u in args.overwrite_units.split(",")
                          if u.strip())
    if not overwrite <= set(UNITS):
        print("invalid --overwrite-units")
        return 2
    if args.apply and not args.yes:
        print("refusing --apply without --yes")
        return 2
    contacts = json.loads(os.environ["WHATSAPP_CONTACTS_JSON"])
    info = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"])
    if info.get("project_id") != PROJECT_ID:
        print("wrong project")
        return 2
    from google.cloud import firestore
    from google.oauth2 import service_account

    db = firestore.Client(
        project=PROJECT_ID,
        credentials=service_account.Credentials.from_service_account_info(info))
    residents, existing, present = {}, {}, set()
    for unit in UNITS:
        snap = db.collection("residents").document(unit).get()
        data = snap.to_dict() or {}
        if snap.exists:
            present.add(unit)
        residents[unit] = [data.get("responsible") or "",
                           data.get("owner") or ""]
        existing[unit] = normalize_phone(data.get("phone") or "") or None
    rows = plan(contacts, residents, existing, present, overwrite)
    counts = {}
    for label, status, unit, phone in rows:
        final = status
        if args.apply and status.startswith("would_write"):
            db.collection("residents").document(unit).set(
                {"phone": phone}, merge=True)
            final = "written" + status[len("would_write"):]
        counts[final] = counts.get(final, 0) + 1
        print(f"{label} {final}")
    print("mode", "apply" if args.apply else "dry-run")
    for status in sorted(counts):
        print("count", status, counts[status])
    return 0


if __name__ == "__main__":
    sys.exit(main())
