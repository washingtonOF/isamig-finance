"""Counts-only, read-only inventory for the residentFinanceScope fail-closed gate.

Purpose: prove whether every projected unit already has an explicit
``resident_projection_scopes/{unit}`` doc that matches the projection, before
the Firestore rule stops accepting a missing scope doc.

Privacy: reads only ``paymentSchema``/``authorizedUid`` from projection month
docs and ``enabled``/``authorizedUid`` from scope docs (field-selected
queries). Prints only unit ids, month counts and category names -- never a
UID, name, document number or any financial value. Performs no writes.
"""

UNITS = tuple(
    str(floor * 100 + n)
    for floor in range(1, 7)
    for n in range(1, 5 if floor < 6 else 3)
)

# Categories that mean "fail-closed would newly lock out a resident who can
# read today" -- the gate must stay open while any of these is non-zero.
BLOCKERS = ("projection_scope_missing",)


def classify(months, scope):
    """Classify one unit.

    ``months``: list of dicts with paymentSchema/authorizedUid (may be []).
    ``scope``: dict with enabled/authorizedUid, or None when the doc is absent.
    """
    readable = [
        m for m in months
        if m.get("paymentSchema") == 1 and isinstance(m.get("authorizedUid"), str)
        and m.get("authorizedUid")
    ]
    if not months:
        return "no_projection_scope_present" if scope is not None else "no_projection_no_scope"
    if not readable:
        # Nothing a resident can read today (schema/UID binding already denies).
        return "projection_unreadable_today"
    uids = {m["authorizedUid"] for m in readable}
    if len(uids) > 1:
        return "projection_multiple_uids"
    uid = next(iter(uids))
    if scope is None:
        return "projection_scope_missing"
    if scope.get("enabled") is not True or not isinstance(scope.get("authorizedUid"), str) \
            or not scope.get("authorizedUid"):
        return "projection_scope_partial_or_disabled"
    if scope["authorizedUid"] != uid:
        return "projection_scope_uid_mismatch"
    if len(readable) != len(months):
        return "projection_scope_ok_with_unreadable_months"
    return "projection_scope_ok"


def inventory(db, units=UNITS, log=print):
    """Read-only scan. Returns {unit: (category, month_count)} and totals."""
    results = {}
    totals = {}
    for unit in units:
        months = [
            snap.to_dict() or {}
            for snap in db.collection("finance_units").document(unit)
            .collection("months")
            .select(["paymentSchema", "authorizedUid"])
            .stream()
        ]
        scope_snap = db.collection("resident_projection_scopes").document(unit).get()
        scope = None
        if scope_snap.exists:
            data = scope_snap.to_dict() or {}
            scope = {k: data.get(k) for k in ("enabled", "authorizedUid")}
        category = classify(months, scope)
        results[unit] = (category, len(months))
        totals[category] = totals.get(category, 0) + 1
        log(unit, category, "months=%d" % len(months))
    blockers = sum(totals.get(c, 0) for c in BLOCKERS)
    log("TOTAL units=%d blockers=%d" % (len(units), blockers),
        " ".join("%s=%d" % (c, totals[c]) for c in sorted(totals)))
    log("FAIL_CLOSED_READY" if blockers == 0 else "FAIL_CLOSED_BLOCKED")
    return results, totals
