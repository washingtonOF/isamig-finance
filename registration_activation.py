"""Server-side activation primitives; never expose resident registry publicly."""
import hashlib
import secrets
import hmac
from datetime import datetime, timezone, timedelta
from document_hash import document_key
from registration_validation import normalize_cpf, resolve_registration

def issue_activation(cpf, residents, now=None):
    now = now or datetime.now(timezone.utc)
    result = resolve_registration(cpf, residents)
    if result["status"] != "matched":
        raise ValueError("Registration requires manual review")
    token = secrets.token_urlsafe(24)
    normalized = normalize_cpf(cpf)
    return token, {
        "tokenHash": hashlib.sha256(token.encode()).hexdigest(),
        # HMAC key only -- the plaintext CPF is never persisted in the
        # activation record. (The token hash above is fine: tokens are
        # high-entropy random values, unlike enumerable CPF digits.)
        "cpfKey": document_key(normalized),
        "unit": result["unit"],
        "expiresAt": now + timedelta(hours=48),
        "used": False,
    }

def verify_activation(cpf, token, record, residents, now=None):
    now = now or datetime.now(timezone.utc)
    if not isinstance(token, str) or len(token) != 32 or not record:
        return None
    if record.get("used") is not False or record["expiresAt"] <= now:
        return None
    if not hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest(), record["tokenHash"]):
        return None
    normalized = normalize_cpf(cpf)
    if not normalized:
        return None
    # Preferred: compare the HMAC key stored by issue_activation.
    key = record.get("cpfKey")
    if isinstance(key, str) and len(key) == 64:
        if not hmac.compare_digest(document_key(normalized), key):
            return None
    elif record.get("cpf") != normalized:
        # Deprecated fallback for activation records issued before the
        # HMAC change; tokens expire in 48h, so remove this branch once
        # no pre-change token can still be valid.
        return None
    result = resolve_registration(normalized, residents)
    if result["status"] != "matched" or result["unit"] != record["unit"]:
        return None
    return {"unit": result["unit"], "masked_name": result["masked_name"], "masked_cpf": "***.***.***-" + normalized[-2:]}

# Caller must consume the token in a trusted atomic transaction before
# granting any registration capability. Verification alone grants no access.
