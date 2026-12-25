"""Per-IP rate limiting (slowapi, a port of Flask-Limiter).

Used as a decorator on an endpoint: `@limiter.limit(login_limit)`. The endpoint
must take `request: Request` so slowapi can read the client IP.

Storage is in-process memory: fine for one API process and a single user. The
counters reset when the API restarts. (Use `storage_uri=redis://...` if the API is
ever run with several worker processes.)
"""

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.core.config import get_settings
from app.core.errors import error_body


def client_ip(request: Request) -> str:
    """The visitor's address. On Render every request arrives from Render's proxy, so without
    this all visitors would share one limit. Cloudflare, in front of Render, overwrites
    CF-Connecting-IP, so it is trusted there and ignored everywhere else (anyone can send it).
    """
    if get_settings().render:
        forwarded = request.headers.get("cf-connecting-ip", "").strip()
        if forwarded:
            return forwarded
    return get_remote_address(request)


limiter = Limiter(key_func=client_ip, storage_uri="memory://")


def login_limit() -> str:
    """Read the limit at request time, so LOGIN_RATE_LIMIT changes need no code change."""
    return get_settings().login_rate_limit


def chat_limit() -> str:
    """Per-IP limit for POST /chat (CHAT_RATE_LIMIT), protects the Groq free-tier quota."""
    return get_settings().chat_rate_limit


def insight_limit() -> str:
    """Insights are cached and small, and one screen may ask for two at once."""
    return "60/minute"


async def rate_limit_exceeded_handler(_: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        error_body(
            "RATE_LIMITED",
            "Too many attempts. Try again later.",
            {"limit": str(exc.detail)},
        ),
        status_code=429,
        # Upper bound for a per-minute window; clients should wait at most this long.
        headers={"Retry-After": "60"},
    )
