"""Rate limiter for webhook requests.

The in-process rate limiter tracks requests per IP with an LRU eviction
policy.  For production multi-worker deployments behind a reverse proxy,
use nginx ``limit_req`` as the primary rate limiter — this module serves
as a per-worker safety net.
"""

import os
import time
from collections import OrderedDict

from fraisier._env import get_int_env

_MAX_TRACKED_IPS = 256


def configured_rate_limit() -> int:
    """Requests per minute per client: ``FRAISIER_WEBHOOK_RATE_LIMIT``.

    ``FRAISIER_RATE_LIMIT``, which the server used to validate without the
    limiter ever reading it, is honoured when the documented name is unset.
    """
    name = (
        "FRAISIER_WEBHOOK_RATE_LIMIT"
        if os.getenv("FRAISIER_WEBHOOK_RATE_LIMIT") is not None
        or os.getenv("FRAISIER_RATE_LIMIT") is None
        else "FRAISIER_RATE_LIMIT"
    )
    return get_int_env(name, default=10, min_value=1)


_RATE_LIMIT = configured_rate_limit()
_request_times: OrderedDict[str, list[float]] = OrderedDict()

# Trusted proxy IPs whose X-Forwarded-For header we honour
_TRUSTED_PROXIES: set[str] = set(
    filter(None, os.getenv("FRAISIER_TRUSTED_PROXIES", "").split(","))
)


def get_client_ip(
    remote_addr: str,
    *,
    headers: dict[str, str] | None = None,
    trusted_proxies: set[str] | None = None,
) -> str:
    """Extract the real client IP, respecting trusted proxy headers.

    When *remote_addr* is a trusted proxy, its ``X-Real-IP`` is used, else the
    rightmost ``X-Forwarded-For`` entry that is not a trusted proxy: entries
    to its left were written by the client, which may write anything there.
    """
    proxies = trusted_proxies if trusted_proxies is not None else _TRUSTED_PROXIES
    if not proxies or remote_addr not in proxies or not headers:
        return remote_addr

    # X-Real-IP takes precedence (single value, set by nginx)
    real_ip = headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()

    # X-Forwarded-For: client, proxy1, proxy2 — each proxy appends the peer
    # it saw, so walk back from the right past the proxies we trust.
    xff = headers.get("x-forwarded-for")
    if xff:
        hops = [h.strip() for h in xff.split(",") if h.strip()]
        for hop in reversed(hops):
            if hop not in proxies:
                return hop

    return remote_addr


def check_rate_limit(client_ip: str) -> bool:
    """Return True if the request is within the rate limit (per minute)."""
    now = time.time()
    while len(_request_times) > _MAX_TRACKED_IPS:
        _request_times.popitem(last=False)
    window = [t for t in _request_times.get(client_ip, []) if now - t < 60]
    _request_times[client_ip] = window
    _request_times.move_to_end(client_ip)
    if len(window) >= _RATE_LIMIT:
        return False
    _request_times[client_ip].append(now)
    return True


def reset() -> None:
    """Reset rate limiter state (for testing)."""
    _request_times.clear()
