"""Validation for official boleto links returned by the Cora detail API."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit


def safe_boleto_url(url):
    if not isinstance(url, str) or not url or len(url) > 4096 or any(c.isspace() for c in url) or "\\" in url:
        return None
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme == "https" and (host in ("cora.com.br", "storage.googleapis.com") or host.endswith(".cora.com.br"))
            and parsed.username is None and parsed.password is None and parsed.port in (None, 443)
        ):
            return url
    except ValueError:
        pass
    return None


def boleto_link(detail, now):
    options = detail.get("payment_options") or {}
    slip = options.get("bank_slip") if isinstance(options, dict) else None
    url = safe_boleto_url(slip.get("url")) if isinstance(slip, dict) else None
    if not url:
        return None, None
    params = parse_qs(urlsplit(url).query)
    try:
        if "X-Goog-Date" in params or "X-Goog-Expires" in params:
            signed_at = datetime.strptime(params["X-Goog-Date"][0], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            expires = signed_at + timedelta(seconds=int(params["X-Goog-Expires"][0]))
        elif "Expires" in params:
            expires = datetime.fromtimestamp(int(params["Expires"][0]), timezone.utc)
        else:
            return url, None
    except (KeyError, ValueError, OverflowError, OSError):
        return None, None
    return (url, expires) if expires > now else (None, None)
