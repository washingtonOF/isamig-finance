from scripts.populate_resident_phone import normalize_phone, plan

RES = {"602": ["Sacha Souza", ""], "101": ["Eveline Oliveira", ""],
       "102": ["Maria Fatima Silva", ""], "103": ["Jose Carlos", ""],
       "104": ["Jose Maria", ""], "201": ["Milton Fontenelle", ""],
       "202": ["Simone Almeida", ""], "203": ["Rafaela Almeida", ""],
       "204": ["Washington Souza", ""]}
PRESENT = set(RES)

def rows(contacts, existing=None, overwrite=frozenset()):
    return {(r[0], r[1]) for r in plan(contacts, RES, existing or {}, PRESENT,
                                       overwrite)}

def test_normalize():
    assert normalize_phone("+55 85 8973-0000") == "85989730000"
    assert normalize_phone("+55 85 9960-0000") == "85999600000"
    assert normalize_phone("+56 9 6355 0000") == "56963550000"
    assert normalize_phone("") is None

def test_matches():
    c = [{"name": "Sacha Ap. 602", "unit": "602"},
         {"name": "~ Eveline Oliveira", "phone": "+55 85 8973-0000"},
         {"name": "~ Fatima", "phone": "+55 85 9960-0000"},
         {"name": "~ Jose", "phone": "+56 9 6355 0000"},
         {"name": "~ Miltinho Fontenelle", "phone": "+55 85 9929-0000"},
         {"name": "~ Simonee", "phone": "+55 85 8776-0000"},
         {"name": "~ Deus é fiel", "phone": "+55 62 9121-0000"},
         {"name": "+55 85 9203-0000", "phone": "+55 85 9203-0000"}]
    got = rows(c)
    assert ("602", "no_phone_visible") in got
    assert ("101", "would_write") in got
    assert ("102", "would_write") in got  # Fatima token in full name
    assert any(s == "ambiguous_name" for _, s in got)  # two Joses
    assert ("201", "would_write_variant") in got
    assert ("202", "would_write_variant") in got
    assert any(s == "unmatchable_label" for _, s in got)
    assert any(s == "unnamed_skip" for _, s in got)

def test_no_overwrite():
    c = [{"name": "Eveline Oliveira", "phone": "+55 85 8973-0000"}]
    assert ("101", "existing_phone_differs") in rows(c, {"101": "85911110000"})
    assert ("101", "already_set") in rows(c, {"101": "85989730000"})


def test_overwrite_only_listed_unit():
    c = [{"name": "Eveline Oliveira", "phone": "+55 85 8973-0000"},
         {"name": "Simone Almeida", "phone": "+55 85 8776-0000"}]
    existing = {"101": "85911110000", "202": "85922220000"}
    got = rows(c, existing, frozenset({"101"}))
    assert ("101", "would_write_overwrite") in got
    assert ("202", "existing_phone_differs") in got
    # same phone stays already_set even when listed
    got = rows(c[:1], {"101": "85989730000"}, frozenset({"101"}))
    assert ("101", "already_set") in got
