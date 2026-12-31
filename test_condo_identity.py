import pytest
from condo_identity import identity_from_statement, valid_cnpj

def test_valid_cnpj_checksum():
    assert valid_cnpj("11222333000181")
    assert not valid_cnpj("11222333000182")
    assert not valid_cnpj("11111111111111")

def test_identity_from_header():
    data = identity_from_statement({"header": {"businessName": "Condominio Exemplo", "businessDocument": "11222333000181"}})
    assert data["cnpj"] == "11.222.333/0001-81"
    assert data["endereco"] == "Avenida Dioguinho, 6100"

def test_identity_rejects_missing():
    with pytest.raises(ValueError):
        identity_from_statement({"header": {"businessName": "", "businessDocument": ""}})
