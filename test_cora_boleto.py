from datetime import datetime, timezone

from cora_boleto import boleto_link, safe_boleto_url


def test_cora_boleto_url_safety_and_expiration():
    url = "https://storage.googleapis.com/demo/boleto.pdf?X-Goog-Date=20261129T000000Z&X-Goog-Expires=3600"
    detail = {"payment_options": {"bank_slip": {"url": url}}}
    assert boleto_link(detail, datetime(2026, 11, 29, 0, 30, tzinfo=timezone.utc)) == (
        url, datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc),
    )
    assert boleto_link(detail, datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc)) == (None, None)
    assert safe_boleto_url("https://boleto.cora.com.br/demo") is not None
    assert safe_boleto_url("https://cora.com.br.example.org/demo") is None
    assert safe_boleto_url("https://cora.com.br:invalid/demo") is None
    assert safe_boleto_url("http://cora.com.br/demo") is None
