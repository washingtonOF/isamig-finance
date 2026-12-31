"""Cora transport guards: bounded responses, tolerant token expiry.

No network and no credentials: the client is built without __init__
and given a fake opener.
"""
import io
import json

import pytest

import cora_client
from cora_client import CoraClient


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
        return False


class _Opener:
    def __init__(self, body):
        self.body = body
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        return _Response(self.body)


def _client(body):
    client = CoraClient.__new__(CoraClient)
    client.base = "https://example.invalid"
    client.client_id = "test-client"
    client.opener = _Opener(body)
    client._token = None
    client._expiry = 0
    return client


def test_json_response_is_parsed():
    client = _client(json.dumps({"ok": True}).encode())
    assert client._json("/bank-statement/statement") == {"ok": True}


def test_oversized_response_is_rejected_without_parsing():
    client = _client(b"x" * (cora_client.MAX_RESPONSE_BYTES + 1))
    with pytest.raises(ValueError, match="too large"):
        client._json("/bank-statement/statement")


def test_token_expiry_accepts_string_and_float_shapes():
    for expires in ("3600", 3600.0, 3600):
        body = json.dumps(
            {"access_token": "tok", "expires_in": expires}).encode()
        assert _client(body)._access_token() == "tok"


def test_token_expiry_garbage_does_not_crash_or_cache_forever():
    body = json.dumps(
        {"access_token": "tok", "expires_in": "soon"}).encode()
    client = _client(body)
    assert client._access_token() == "tok"
    # Expiry falls back to "already due", so the next call re-requests
    # instead of reusing a token of unknown lifetime.
    assert client._expiry <= cora_client.time.monotonic() + 1


def test_invoice_id_is_quoted_and_validated():
    client = _client(b"{}")
    client._token = "tok"
    client._expiry = cora_client.time.monotonic() + 3600
    client.invoice_details("a/b?c")
    assert client.opener.requests[0].full_url.endswith("/v2/invoices/a%2Fb%3Fc")
    for bad in ("", ".", "..", None, 42):
        with pytest.raises(ValueError):
            client.invoice_details(bad)
