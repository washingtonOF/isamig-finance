import re

from document_hash import document_key, stored_document_key

def normalize_cpf(value):
    digits = re.sub(r"[^0-9]", "", str(value or ""))
    if len(digits) != 11 or len(set(digits)) == 1:
        return None
    for size in (9, 10):
        remainder = sum(int(digits[i]) * (size + 1 - i) for i in range(size)) % 11
        if int(digits[size]) != (0 if remainder < 2 else 11 - remainder):
            return None
    return digits

def resolve_registration(cpf, residents):
    """Match a registration request against the resident registry.

    ``cpf`` may be a plaintext CPF string (submitted by the user) or a
    record carrying a ``cpfKey`` (e.g. a registration claim whose
    plaintext CPF was already scrubbed by the processor). Matching is
    always done by HMAC key (residents["cpfKey"]); the legacy plaintext
    "cpf" field in a resident record is still accepted only until the
    migration (scripts/migrate_remove_plaintext_cpf.py) removes it.
    The comparison never exposes which form matched.
    """
    if isinstance(cpf, dict):
        key = stored_document_key(cpf)
    else:
        normalized = normalize_cpf(cpf)
        key = document_key(normalized) if normalized else None
    if not key:
        return {"status": "invalid"}
    matches = [(unit, data) for unit, data in residents.items()
               if stored_document_key(data) == key]
    if not matches:
        return {"status": "not_found"}
    if len(matches) != 1 or matches[0][0] == "204":
        return {"status": "review"}
    unit, data = matches[0]
    name = str(data.get("responsible") or data.get("owner") or "").strip().split()
    if not name:
        return {"status": "review"}
    # Internal result only. Do not expose unit or name before identity checks.
    return {"status": "matched", "unit": unit, "masked_name": name[0] + " ****"}
