"""Unit tests for the counts-only scope inventory (fake Firestore, no writes)."""
from resident_scope_inventory import UNITS, classify, inventory

OK_MONTH = {"paymentSchema": 1, "authorizedUid": "uid-secret-a"}
OK_SCOPE = {"enabled": True, "authorizedUid": "uid-secret-a"}


def test_units_are_the_22_condo_units():
    assert len(UNITS) == 22 and UNITS[0] == "101" and UNITS[-1] == "602"


def test_classify_matrix():
    assert classify([], None) == "no_projection_no_scope"
    assert classify([], OK_SCOPE) == "no_projection_scope_present"
    assert classify([OK_MONTH], OK_SCOPE) == "projection_scope_ok"
    assert classify([OK_MONTH], None) == "projection_scope_missing"
    assert classify([OK_MONTH], {}) == "projection_scope_partial_or_disabled"
    assert classify([OK_MONTH], {"enabled": False, "authorizedUid": "uid-secret-a"}) \
        == "projection_scope_partial_or_disabled"
    assert classify([OK_MONTH], {"enabled": True}) == "projection_scope_partial_or_disabled"
    assert classify([OK_MONTH], {"enabled": True, "authorizedUid": "uid-secret-b"}) \
        == "projection_scope_uid_mismatch"
    assert classify([OK_MONTH, {"paymentSchema": 1, "authorizedUid": "uid-secret-b"}], OK_SCOPE) \
        == "projection_multiple_uids"
    assert classify([{"paymentSchema": 2, "authorizedUid": "uid-secret-a"}], None) \
        == "projection_unreadable_today"
    assert classify([{"paymentSchema": 1}], None) == "projection_unreadable_today"
    assert classify([OK_MONTH, {"paymentSchema": 2}], OK_SCOPE) \
        == "projection_scope_ok_with_unreadable_months"


class _Snap:
    def __init__(self, data):
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return dict(self._data) if self._data else None


class _Query:
    def __init__(self, docs):
        self._docs = docs
        self.selected = None

    def select(self, fields):
        self.selected = fields
        return self

    def stream(self):
        return [_Snap(d) for d in self._docs]


class _Doc:
    def __init__(self, db, path):
        self._db, self._path = db, path

    def collection(self, name):
        return _Collection(self._db, self._path + "/" + name)

    def get(self):
        return _Snap(self._db.data.get(self._path))


class _Collection:
    def __init__(self, db, path):
        self._db, self._path = db, path

    def document(self, doc_id):
        return _Doc(self._db, self._path + "/" + doc_id)

    def stream(self):  # pragma: no cover - inventory must not scan whole collections
        raise AssertionError("unbounded collection scan")


class _FakeDb:
    """Only the two paths the inventory may touch; any write would AttributeError."""

    def __init__(self, months_by_unit, scopes_by_unit):
        self.data = {"resident_projection_scopes/" + u: s
                     for u, s in scopes_by_unit.items()}
        self._months = months_by_unit

    def collection(self, name):
        if name == "finance_units":
            return _FinanceUnits(self)
        assert name == "resident_projection_scopes"
        return _Collection(self, name)


class _FinanceUnits:
    def __init__(self, db):
        self._db = db

    def document(self, unit):
        months = self._db._months.get(unit, [])
        return _FinanceUnitDoc(months)


class _FinanceUnitDoc:
    def __init__(self, months):
        self._months = months

    def collection(self, name):
        assert name == "months"
        return _Query(self._months)


def test_inventory_counts_only_and_never_prints_uid():
    db = _FakeDb(
        months_by_unit={"102": [OK_MONTH], "103": [OK_MONTH]},
        scopes_by_unit={"102": OK_SCOPE},
    )
    lines = []
    results, totals = inventory(db, units=("101", "102", "103"),
                                  log=lambda *a: lines.append(" ".join(map(str, a))))
    assert results["101"] == ("no_projection_no_scope", 0)
    assert results["102"] == ("projection_scope_ok", 1)
    assert results["103"] == ("projection_scope_missing", 1)
    assert totals["projection_scope_missing"] == 1
    output = "\n".join(lines)
    assert "uid-secret" not in output
    assert "FAIL_CLOSED_BLOCKED" in output


def test_inventory_ready_when_no_blockers():
    db = _FakeDb(months_by_unit={"102": [OK_MONTH]}, scopes_by_unit={"102": OK_SCOPE})
    lines = []
    inventory(db, units=("101", "102"), log=lambda *a: lines.append(" ".join(map(str, a))))
    assert "FAIL_CLOSED_READY" in "\n".join(lines)
