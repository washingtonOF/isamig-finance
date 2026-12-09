"""Test-only pepper for document identifiers.

``document_hash`` fails closed when no pepper is configured, so the test
suite sets a clearly-marked test pepper here. This value is NOT a secret
and must NEVER be used outside tests: it exists only so unit tests can
exercise the HMAC code paths without a secret store. Production and CI
sync workflows must set CPF_PEPPER from the GitHub Secret of the same
name (see FINANCE_SYNC.md).
"""

import os

os.environ.setdefault("CPF_PEPPER", "test-pepper-only-do-not-use-in-production")
