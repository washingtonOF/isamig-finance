import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("CPF_PEPPER", "test-pepper-only")

from document_hash import document_key  # noqa: E402
from scripts.populate_resident_cpf import UNITS, run, valid_cpf  # noqa: E402

# Well-known valid test CPF (not a real person's document in fixtures).
TEST_CPF = "52998224725"


class Snap:
    def __init__(self, data):
        self._data = data
        self.exists = data is not None

    def to_dict(self):
        return self._data


class Doc:
    def __init__(self, store, key):
        self.store, self.key = store, key

    def get(self):
        return Snap(self.store.get(self.key))

    def set(self, data, merge=False):
        if merge and self.key in self.store:
            self.store[self.key] = {**self.store[self.key], **data}
        else:
            self.store[self.key] = dict(data)


class Query:
    def __init__(self, docs):
        self.docs = docs

    def stream(self):
        return iter([Snap(d) for d in self.docs])


class Collection:
    def __init__(self, store):
        self.store = store

    def document(self, key):
        return Doc(self.store, key)

    def where(self, field, op, value):
        return Query([d for d in self.store.values() if d.get(field) == value])


class FakeDB:
    def __init__(self, data):
        self.data = data

    def collection(self, name):
        return Collection(self.data.setdefault(name, {}))


class FakeClient:
    def invoice_details(self, invoice_id):
        return {"id": invoice_id,
                "customer": {"name": "Fixture",
                             "document": {"identity": TEST_CPF}}}


def make_db():
    payer = document_key(TEST_CPF)
    return FakeDB({
        "unit_payer_links": {"101": {"payer": payer},
                             "401": {"payer": "shared"},
                             "501": {"payer": "shared"}},
        "cora_invoice_private": {"h": {"id": "inv1", "payer": payer}},
        "cora_import_private": {payer: {"name": "Fixture Name"}},
        "residents": {"101": {"responsible": "", "cpf": ""}},
    })


def test_valid_cpf():
    assert valid_cpf(TEST_CPF)
    assert not valid_cpf("11111111111")
    assert not valid_cpf("52998224726")
    assert not valid_cpf("123")


def test_dry_run_writes_nothing():
    db = make_db()
    results = run(db, FakeClient(), apply=False)
    assert results["101"] == "would_write"
    assert results["401"] == results["501"] == "shared_payer_needs_review"
    assert results["102"] == "no_link"
    assert db.data["residents"]["101"]["cpf"] == ""
    assert set(results) == set(UNITS) and len(UNITS) == 22


def test_apply_writes_cpf_and_name():
    db = make_db()
    results = run(db, FakeClient(), apply=True)
    assert results["101"] == "written"
    assert db.data["residents"]["101"]["cpf"] == TEST_CPF
    assert db.data["residents"]["101"]["responsible"] == "Fixture Name"
