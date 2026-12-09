import hashlib
import hmac

import pytest

from document_hash import (
    cpf_key,
    document_key,
    get_pepper,
    matches_document,
    matches_stored_key,
    stored_document_key,
)

PEPPER = "test-pepper-only-do-not-use-in-production"


def test_hmac_key_is_deterministic_and_pepper_bound():
    key = document_key("52998224725", pepper=PEPPER)
    assert key == hmac.new(PEPPER.encode(), b"52998224725", hashlib.sha256).hexdigest()
    assert key == document_key("529.982.247-25", pepper=PEPPER)
    assert key != hashlib.sha256(b"52998224725").hexdigest()
    assert document_key("52998224725", pepper="other-pepper") != key


def test_cnpj_and_cpf_lengths():
    assert document_key("11222333000181", pepper=PEPPER) is not None  # CNPJ, 14 digits
    assert cpf_key("11222333000181", pepper=PEPPER) is None  # CNPJ is not a CPF
    assert cpf_key("52998224725", pepper=PEPPER) is not None
    assert document_key("123456", pepper=PEPPER) is None
    assert document_key(None, pepper=PEPPER) is None


def test_missing_pepper_fails_closed(monkeypatch):
    monkeypatch.delenv("CPF_PEPPER", raising=False)
    monkeypatch.delenv("DOCUMENT_PEPPER", raising=False)
    with pytest.raises(RuntimeError, match="pepper"):
        get_pepper()
    with pytest.raises(RuntimeError, match="pepper"):
        document_key("52998224725")
    # An explicit pepper still works when the environment has none.
    assert document_key("52998224725", pepper=PEPPER) is not None


def test_pepper_env_alias(monkeypatch):
    monkeypatch.delenv("CPF_PEPPER", raising=False)
    monkeypatch.setenv("DOCUMENT_PEPPER", PEPPER)
    assert get_pepper() == PEPPER


def test_matches_document_uses_constant_time_compare():
    key = document_key("52998224725", pepper=PEPPER)
    assert matches_document("529.982.247-25", key, pepper=PEPPER)
    assert not matches_document("52998224726", key, pepper=PEPPER)
    assert not matches_document("52998224725", "not-a-key", pepper=PEPPER)


def test_stored_key_prefers_cpf_key_and_falls_back_to_legacy_cpf():
    key = document_key("52998224725", pepper=PEPPER)
    assert stored_document_key({"cpfKey": key}, pepper=PEPPER) == key
    # Legacy record: only a plaintext "cpf" -- derives the same key so
    # existing records keep working until the migration removes the field.
    assert stored_document_key({"cpf": "529.982.247-25"}, pepper=PEPPER) == key
    assert stored_document_key({}, pepper=PEPPER) is None
    assert stored_document_key({"cpfKey": "not-a-key", "cpf": "52998224725"}, pepper=PEPPER) == key


def test_matches_stored_key():
    key = document_key("52998224725", pepper=PEPPER)
    assert matches_stored_key({"cpfKey": key}, "52998224725", pepper=PEPPER)
    assert matches_stored_key({"cpf": "52998224725"}, "52998224725", pepper=PEPPER)
    assert not matches_stored_key({"cpfKey": key}, "11111111111", pepper=PEPPER)
    assert not matches_stored_key({}, "52998224725", pepper=PEPPER)
