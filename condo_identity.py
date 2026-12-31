"""Fetch condominium legal identity from Cora statement header.

Writes docs/lgpd/condominio.json. Never prints name/document values.
"""
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from cora_client import CoraClient

def valid_cnpj(digits):
    if not isinstance(digits, str) or len(digits) != 14 or not digits.isdigit():
        return False
    if len(set(digits)) == 1:
        return False
    for size, weights in ((12, [5,4,3,2,9,8,7,6,5,4,3,2]), (13, [6,5,4,3,2,9,8,7,6,5,4,3,2])):
        total = sum(int(d)*w for d, w in zip(digits[:size], weights))
        check = 0 if total % 11 < 2 else 11 - total % 11
        if check != int(digits[size]):
            return False
    return True

def format_cnpj(d):
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"

def identity_from_statement(statement):
    header = statement.get("header") if isinstance(statement, dict) else None
    if not isinstance(header, dict):
        raise ValueError("Cora statement header unavailable")
    name = header.get("businessName")
    document = header.get("businessDocument")
    digits = "".join(ch for ch in document if ch.isdigit()) if isinstance(document, str) else ""
    if not isinstance(name, str) or not name.strip() or not valid_cnpj(digits):
        raise ValueError("Cora condominium identity unavailable or invalid")
    return {
        "razaoSocial": name.strip(),
        "cnpj": format_cnpj(digits),
        "endereco": "Avenida Dioguinho, 6100",
        "responsavel": "Washington Santos de Souza",
        "email": "washington.s.souza@gmail.com",
        "telefone": "(85) 98581-8985",
        "fonte": "Banco Cora, cabecalho do extrato (businessName/businessDocument)",
        "atualizadoEm": datetime.now(ZoneInfo("America/Fortaleza")).date().isoformat(),
    }

def main():
    today = datetime.now(ZoneInfo("America/Fortaleza")).date()
    statement = CoraClient().statement((today-timedelta(days=31)).isoformat(), today.isoformat())
    identity = identity_from_statement(statement)
    out = Path("docs/lgpd/condominio.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(identity, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Condominium identity written; values omitted.")

if __name__ == "__main__":
    main()
