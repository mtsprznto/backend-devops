# =============================================================================
# Middleware -- Security layer for the API
# =============================================================================
# This module contains three middleware classes that form the security layer:
#
# 1. RateLimitMiddleware: Prevents brute-force attacks by limiting requests
#    per IP per time window. Applied to all endpoints, with stricter limits
#    on auth endpoints.
#
# 2. SecurityHeadersMiddleware: Adds security headers to all responses.
#    These headers instruct browsers to enforce security policies.
#
# 3. RequestLoggingMiddleware: Logs every request with timing, status code,
#    and user identity. Provides an audit trail for security investigations.
#
# Why middleware (not decorators):
# - Middleware applies to ALL requests. Decorators must be added per-endpoint.
# - Middleware runs before the endpoint logic. Decorators run after URL routing.
# - Middleware cannot be accidentally forgotten. Decorators can.
#
# Why in-memory rate limiting (not Redis):
# - This is a single-server deployment. In-memory is sufficient.
# - For multi-server deployments, move to Redis (same algorithm, different backend).
# - The sliding window counter is accurate enough for rate limiting (not payment).

import logging
import time
from collections import defaultdict

from django.http import JsonResponse

logger = logging.getLogger("blog.middleware")


# =============================================================================
# Rate Limiting
# =============================================================================
class RateLimitMiddleware:
    """Sliding window rate limiter.

    Algorithm: Fixed window counter with per-IP tracking.
    - Each IP gets a counter per time window (60 seconds).
    - When the counter exceeds the limit, return 429 Too Many Requests.
    - Counters reset every 60 seconds (old windows are pruned on access).

    Why fixed window over sliding window:
    - Fixed window is simpler to implement and understand.
    - Sliding window is more accurate but requires storing timestamps.
    - For rate limiting, fixed window is the industry standard (nginx, Cloudflare).

    Configuration:
    - Default limit: 100 requests/minute per IP (all endpoints).
    - Auth limit: 10 requests/minute per IP (login, register, refresh).
    - These limits are generous enough for normal use but prevent abuse.

    Thread safety:
    - Python's GIL protects dict operations (setdefault, +=) from race conditions.
    - For multi-process deployments (Gunicorn with multiple workers), each worker
      has its own counter. This is acceptable: 4 workers * 100 requests = 400
      requests/minute effective limit. Adjust limits accordingly.
    """

    # Paths that get stricter rate limiting (auth endpoints).
    AUTH_PATHS = ("/api/auth/login", "/api/auth/register", "/api/auth/refresh")

    def __init__(self, get_response):
        self.get_response = get_response
        # {ip: {window_start: count}}
        self._counters: dict[str, dict[int, int]] = defaultdict(lambda: defaultdict(int))
        self._window = 60  # seconds
        self._default_limit = 100  # requests per window
        self._auth_limit = 10  # requests per window for auth paths

    def __call__(self, request):
        ip = self._get_client_ip(request)
        now = int(time.time())
        window_start = now - (now % self._window)

        path = request.path
        limit = self._auth_limit if path.startswith(self.AUTH_PATHS) else self._default_limit

        # Increment counter for this IP/window
        self._counters[ip][window_start] += 1
        count = self._counters[ip][window_start]

        # Prune old windows (keep only current and previous)
        if count == 1:
            # First request in this window -- clean up old windows.
            # Delete old keys instead of rebuilding the dict, because
            # rebuilding with a dict comprehension replaces the defaultdict
            # with a plain dict, which causes KeyError on the next window.
            cutoff = window_start - self._window
            old_windows = [k for k in self._counters[ip] if k < cutoff]
            for k in old_windows:
                del self._counters[ip][k]

        if count > limit:
            retry_after = window_start + self._window - now
            logger.warning(
                "Rate limit exceeded: ip=%s path=%s count=%d limit=%d",
                ip, path, count, limit,
            )
            response = JsonResponse(
                {"detail": "Rate limit exceeded. Try again later."},
                status=429,
            )
            response["Retry-After"] = str(retry_after)
            response["X-RateLimit-Limit"] = str(limit)
            response["X-RateLimit-Remaining"] = "0"
            response["X-RateLimit-Reset"] = str(window_start + self._window)
            return response

        response = self.get_response(request)

        # Add rate limit headers to successful responses
        response["X-RateLimit-Limit"] = str(limit)
        response["X-RateLimit-Remaining"] = str(max(0, limit - count))
        response["X-RateLimit-Reset"] = str(window_start + self._window)

        return response

    @staticmethod
    def _get_client_ip(request) -> str:
        """Extract client IP from request.

        Why X-Forwarded-For: In production, the app sits behind a reverse
        proxy (nginx, ALB, Cloudflare). The client IP is in X-Forwarded-For.
        Without this, all requests appear to come from the proxy's IP.

        Why check X-Forwarded-For first: The proxy sets this header. If it's
        not set (direct access in dev), fall back to REMOTE_ADDR.

        Security note: X-Forwarded-For can be spoofed by clients. In production,
        configure the reverse proxy to append (not replace) this header, and
        only trust the last value added by your proxy.
        """
        xff = request.META.get("HTTP_X_FORWARDED_FOR")
        if xff:
            # Take the first IP (original client), not the last (proxy)
            return xff.split(",")[0].strip()
        return request.META.get("REMOTE_ADDR", "unknown")


# =============================================================================
# Security Headers
# =============================================================================
class SecurityHeadersMiddleware:
    """Add security headers to all responses.

    These headers instruct browsers to enforce security policies. Even though
    this is a REST API (not a browser app), the API docs (/api/docs) are
    served by the same application, and browsers will enforce these headers.

    Headers added:
    - Strict-Transport-Security (HSTS): Force HTTPS for 1 year. Prevents
      protocol downgrade attacks. Only effective over HTTPS.
    - X-Content-Type-Options: Prevent MIME type sniffing. Browsers won't
      try to guess the content type from the response body.
    - X-Frame-Options: Prevent clickjacking. The API docs page cannot be
      embedded in an iframe on another site.
    - Referrer-Policy: Control how much referrer information is sent.
      "strict-origin-when-cross-origin" sends full URL for same-origin,
      origin only for cross-origin.
    - Permissions-Policy: Disable browser features not needed by the API
      (camera, microphone, geolocation, etc.).
    - Cache-Control: Prevent caching of API responses. Browsers and proxies
      should not cache dynamic content by default.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        response["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        response["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=()"
        )
        response["Cache-Control"] = "no-store, no-cache, must-revalidate"

        return response


# =============================================================================
# Request Logging
# =============================================================================
class RequestLoggingMiddleware:
    """Log every request with timing and user identity.

    Why this middleware:
    - Provides an audit trail for security investigations.
    - Tracks response times for performance monitoring.
    - Identifies slow endpoints that need optimization.

    What is logged:
    - Method, path, status code, response time (ms), user ID (if authenticated).
    - Not logged: request body (may contain passwords), headers (may contain tokens).

    Why not log request body:
    - The login endpoint contains plaintext passwords.
    - The register endpoint contains passwords.
    - Logging bodies would create a security vulnerability (passwords in log files).
    - For debugging, use Django's DEBUG logging which includes request metadata.

    Log format (JSON in production):
    {"message": "GET /api/posts 200 12ms user=none", "level": "info", ...}
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        start = time.monotonic()
        response = self.get_response(request)
        duration_ms = (time.monotonic() - start) * 1000

        # Extract user ID from response headers (set by auth middleware)
        # or from the request if authenticated
        user_id = getattr(request, "_auth_user_id", "none")

        logger.info(
            "%s %s %s %.0fms user=%s",
            request.method,
            request.path,
            response.status_code,
            duration_ms,
            user_id,
        )

        return response
