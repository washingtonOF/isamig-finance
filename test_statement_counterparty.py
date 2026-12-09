import hashlib
import hmac

from statement_sync import counterparty_document_key

# Test-only pepper, passed explicitly. Never use this value in production;
# production keys come from the CPF_PEPPER secret (see document_hash).
PEPPER = "test-pepper-only-do-not-use-in-production"


def expected_key(digits):
    return hmac.new(PEPPER.encode(), digits.encode(), hashlib.sha256).hexdigest()


def test_counterparty_cpf_is_hashed_without_persisting_document():
    cpf = "52998224725"
    key = counterparty_document_key({"name": "Pessoa", "document": {"identity": cpf}}, pepper=PEPPER)
    assert key == expected_key(cpf)
    assert len(key) == 64
    # The key must NOT be a plain SHA-256 of the digits: CPFs are
    # enumerable, so an unkeyed hash is reversible by dictionary.
    assert key != hashlib.sha256(cpf.encode()).hexdigest()


def test_counterparty_cnpj_is_hashed():
    cnpj = "11222333000181"
    key = counterparty_document_key({"document": {"identity": cnpj}}, pepper=PEPPER)
    assert key == expected_key(cnpj)


def test_counterparty_document_with_punctuation_is_normalized():
    key = counterparty_document_key({"document": "529.982.247-25"}, pepper=PEPPER)
    assert key == expected_key("52998224725")


def test_counterparty_key_changes_with_pepper():
    party = {"document": {"identity": "52998224725"}}
    assert counterparty_document_key(party, pepper="pepper-a") != counterparty_document_key(party, pepper="pepper-b")
    assert counterparty_document_key(party, pepper="pepper-a") == counterparty_document_key(party, pepper="pepper-a")


def test_counterparty_without_valid_document_is_not_indexed():
    assert counterparty_document_key({"name": "Pessoa"}, pepper=PEPPER) is None
    assert counterparty_document_key({"document": "123456"}, pepper=PEPPER) is None
    assert counterparty_document_key(None, pepper=PEPPER) is None
