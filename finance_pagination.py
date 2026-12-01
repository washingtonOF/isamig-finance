"""Bounded pagination for Cora read-only collections. No financial writes."""


def _schema_summary(response, expected_key):
    """Describe JSON structure only; never emit bank values or record contents."""
    if not isinstance(response, dict):
        return f"response_type={type(response).__name__}; expected_field={expected_key}"
    fields = []
    for name, value in response.items():
        if isinstance(name, str) and len(name) <= 64 and name.replace("_", "").isalnum():
            fields.append(f"{name}:{type(value).__name__}")
    fields.sort()
    actual = response.get(expected_key)
    detail = f"; {expected_key}_type={type(actual).__name__}" if expected_key in response else f"; {expected_key}_type=missing"
    # Cora may wrap a collection in a documented JSON object. Report only
    # the wrapper's field names and value types so the next change is evidence-based.
    wrappers = []
    for wrapper in ("data", "result", "statement", "pagination"):
        nested = response.get(wrapper)
        if isinstance(nested, dict):
            nested_fields = sorted(
                f"{name}:{type(value).__name__}"
                for name, value in nested.items()
                if isinstance(name, str) and len(name) <= 64
                and name.replace("_", "").isalnum()
            )
            wrappers.append(f"{wrapper}={','.join(nested_fields[:30])}")
    wrapper_detail = "; nested=" + "|".join(wrappers) if wrappers else ""
    return f"response_type=dict; fields={','.join(fields[:40])}{detail}{wrapper_detail}"


def collect_pages(query, start, end, key, page_size, max_pages=100):
    records = []
    seen = set()
    for page in range(1, max_pages + 1):
        response = query(start, end, page=page)
        if not isinstance(response, dict) or not isinstance(response.get(key), list):
            raise ValueError("Unexpected collection schema: " + _schema_summary(response, key))
        rows = response[key]
        if len(rows) > page_size:
            raise ValueError("Unexpected page size")
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                raise ValueError("Missing record identity")
            if row["id"] in seen:
                raise ValueError("Duplicate identity or repeated page")
            seen.add(row["id"])
            records.append(row)
        if "hasNext" in response:
            has_next = response["hasNext"]
            if type(has_next) is not bool or (has_next and not rows):
                raise ValueError("Invalid pagination continuation")
            if not has_next:
                return records
        elif len(rows) < page_size:
            return records
    raise ValueError("Pagination limit reached")
