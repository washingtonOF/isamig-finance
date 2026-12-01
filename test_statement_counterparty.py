import hashlib

from statement_sync import counterparty_document_key


def test_counterparty_cpf_is_hashed_without_persisting_document():
    cpf = "52998224725"
    key = counterparty_document_key({"name": "Pessoa", "document": {"identity": cpf}})
    assert key == hashlib.sha256(cpf.encode()).hexdigest()
    assert len(key) == 64


def test_counterparty_cnpj_is_hashed():
    cnpj = "11222333000181"
    key = counterparty_document_key({"document": {"identity": cnpj}})
    assert key == hashlib.sha256(cnpj.encode()).hexdigest()


def test_counterparty_document_with_punctuation_is_normalized():
    key = counterparty_document_key({"document": "529.982.247-25"})
    assert key == hashlib.sha256(b"52998224725").hexdigest()


def test_counterparty_without_valid_document_is_not_indexed():
    assert counterparty_document_key({"name": "Pessoa"}) is None
    assert counterparty_document_key({"document": "123456"}) is None
    assert counterparty_document_key(None) is None
