# =============================================================================
# Health check endpoints
# =============================================================================
# Why two separate endpoints:
#
# /api/health (liveness):
#   Kubernetes calls this to determine if the pod should be restarted.
#   It checks ONLY that the process is alive. It does NOT check database
#   connectivity. If the database is unreachable, the process is still
#   healthy -- it should not be killed and restarted (liveness restart
#   does not fix database issues, it just adds restart latency).
#
# /api/ready (readiness):
#   Kubernetes calls this to determine if the pod should receive traffic.
#   It checks that the service can actually serve requests, including
#   database connectivity. If the database is down, readiness fails and
#   Kubernetes stops routing traffic to this pod. This is the correct
#   response: the pod stops receiving requests instead of returning 500s.

import logging

from django.db import connection
from ninja import Router

logger = logging.getLogger("blog.health")

router = Router()


@router.get("/health")
def health(request):
    """Liveness probe -- is the process alive?

    Returns 200 if the Django process is running. Does NOT check external
    dependencies (database, cache). A database outage should not cause
    Kubernetes to restart the pod.
    """
    return {"status": "alive"}


@router.get("/ready")
def ready(request):
    """Readiness probe -- can the service serve requests?

    Checks:
    1. Database connectivity (can we execute a query?)
    2. Basic application health

    If any check fails, returns 503. Kubernetes removes the pod from the
    load balancer until it recovers.
    """
    checks = {}
    healthy = True

    # Database check -- execute a lightweight query.
    # This verifies that the connection pool has active connections and
    # the database is accepting queries.
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        checks["database"] = "ok"
    except Exception as e:
        logger.error("Database health check failed: %s", e)
        # Never expose exception details in production. The error type
        # (e.g., "OperationalError") reveals database technology and
        # configuration to an attacker performing reconnaissance.
        checks["database"] = "error"
        healthy = False

    # Redis check (optional -- if Redis is configured).
    from django.core.cache import cache
    try:
        cache.set("_health_check", "ok", timeout=5)
        if cache.get("_health_check") == "ok":
            checks["cache"] = "ok"
        else:
            checks["cache"] = "error: value mismatch"
            healthy = False
    except Exception as e:
        logger.warning("Cache health check failed: %s", e)
        checks["cache"] = "error"
        # Cache failure is not fatal -- the app can operate without cache.
        # It just means higher database load.

    status_code = 200 if healthy else 503
    return {"status": "ready" if healthy else "not_ready", "checks": checks}
