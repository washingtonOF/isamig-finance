"""Privacy-preserving identifiers for CPF/CNPJ documents.

A CPF has only ~1 billion valid combinations (the last two digits are
check digits), and a CNPJ is enumerable too, so a plain SHA-256 of the
digits is reversible with a dictionary attack. Document identifiers in
this repository must therefore be HMAC-SHA-256 keyed with a secret
pepper that never lives in the repository.

Pepper source, in order:
  1. an explicit ``pepper`` argument (tests and one-off tooling);
  2. the ``CPF_PEPPER`` environment variable;
  3. the ``DOCUMENT_PEPPER`` environment variable (alias).

There is deliberately NO default pepper and NO test pepper in this
module: if no pepper is configured, every function that needs one raises
``RuntimeError`` instead of silently falling back to an unkeyed hash
(fail-closed). In production the pepper must come from a secret store
(GitHub Secret ``CPF_PEPPER`` / Google Secret Manager) and be injected
as an environment variable by the workflow that runs the sync. Tests set
their own test-only pepper (see ``conftest.py``); that value must never
be used outside tests.

Migration note: identifiers created before this change are plain
SHA-256 hashes. They do NOT match HMAC keys, so existing documents and
links must be re-keyed by ``scripts/migrate_remove_plaintext_cpf.py``
before the plaintext ``document``/``cpf`` fields are deleted. Until a
record is migrated, readers below accept the legacy plaintext ``cpf``
field only to derive the new key; nothing in this module ever writes a
plaintext document back to Firestore.
"""

import hashlib
import hmac
import os
import re

ENV_VARS = ("CPF_PEPPER", "DOCUMENT_PEPPER")
_KEY_RE = re.compile(r"^[0-9a-f]{64}$")


def get_pepper(pepper=None):
    """Return the configured pepper, or raise instead of guessing one."""
    if pepper:
        return pepper
    for name in ENV_VARS:
        value = os.environ.get(name)
        if value:
            return value
    raise RuntimeError(
        "Document pepper is not configured: set the CPF_PEPPER "
        "(or DOCUMENT_PEPPER) environment variable from the secret store. "
        "Refusing to derive a document key without a pepper."
    )


def _digits(value, lengths=(11, 14)):
    if value is None:
        return None
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return digits if len(digits) in lengths else None


def document_key(value, *, pepper=None, lengths=(11, 14)):
    """HMAC-SHA-256 hex key for a CPF (11 digits) or CNPJ (14 digits).

    Returns ``None`` when the value has no usable document number.
    Raises ``RuntimeError`` when no pepper is configured.
    """
    digits = _digits(value, lengths)
    if digits is None:
        return None
    return hmac.new(
        get_pepper(pepper).encode("utf-8"),
        digits.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def cpf_key(value, *, pepper=None):
    """HMAC-SHA-256 hex key for a CPF (exactly 11 digits), else ``None``."""
    return document_key(value, pepper=pepper, lengths=(11,))


def matches_document(value, key, *, pepper=None):
    """Constant-time check that ``value`` derives to the stored ``key``."""
    if not isinstance(key, str) or not _KEY_RE.match(key):
        return False
    derived = document_key(value, pepper=pepper)
    if derived is None:
        return False
    return hmac.compare_digest(derived, key)


def stored_document_key(record, *, pepper=None):
    """Key already stored for a Firestore record.

    Prefers the ``cpfKey`` field (the HMAC identifier). For records
    created before the migration, derives the key from the legacy
    plaintext ``cpf`` field so existing links keep working until
    ``scripts/migrate_remove_plaintext_cpf.py`` removes that field.
    Returns ``None`` when neither is usable.
    """
    if not isinstance(record, dict):
        return None
    key = record.get("cpfKey")
    if isinstance(key, str) and _KEY_RE.match(key):
        return key
    return document_key(record.get("cpf"), pepper=pepper)


def matches_stored_key(record, value, *, pepper=None):
    """Check ``value`` against the key stored for ``record`` (either form)."""
    stored = stored_document_key(record, pepper=pepper)
    if stored is None:
        return False
    derived = document_key(value, pepper=pepper)
    if derived is None:
        return False
    return hmac.compare_digest(derived, stored)
