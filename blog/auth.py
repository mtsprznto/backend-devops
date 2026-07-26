# =============================================================================
# Authentication -- JWT tokens + HttpBearer auth
# =============================================================================
# Security architecture for this API:
#
# 1. PASSWORD STORAGE: PBKDF2 (Django default, SHA256, 600k iterations).
#    Why not bcrypt/argon2: No C dependency, sufficient for API tokens.
#    For financial apps, switch to Argon2 via PASSWORD_HASHERS setting.
#
# 2. TOKEN FORMAT: JWT (JSON Web Token) with two tiers:
#    - Access token: 15 minutes, contains user_id. Used for API requests.
#    - Refresh token: 7 days, contains user_id. Used to get new access tokens.
#    Why two tiers: Short-lived access tokens limit exposure window. Long-lived
#    refresh tokens avoid forcing users to re-login frequently.
#
# 3. SIGNING: HMAC-SHA256 using Django's SECRET_KEY.
#    Why HMAC over RSA: Single-server deployment. RSA is for multi-service
#    where services don't share secrets. Here, one key is simpler and faster.
#
# 4. TRANSPORT: Authorization: Bearer <token> header.
#    Why header over cookie: API-first design. Cookies are for browser-based
#    apps. Headers work for any client (mobile, CLI, service-to-service).
#
# 5. AUTH MECHANISM: django-ninja's HttpBearer.
#    HttpBearer extracts the Bearer token from the Authorization header,
#    calls our authenticate() method, and stores the result on request.auth.
#    Endpoints that need auth use `auth=JWTAuth()` on the router or per-route.
#    Endpoints without auth default to None (public).
#
# 6. WHAT IS PROTECTED: Only write endpoints (create post, create comment).
#    Read endpoints (list, search, detail) are public. This matches the
#    business requirement: anyone can read a blog, only authenticated users
#    can write.

import logging
from datetime import datetime, timedelta, timezone

import jwt
from django.conf import settings
from ninja.security import HttpBearer

from blog.models import User

logger = logging.getLogger("blog.auth")

# =============================================================================
# Token configuration
# =============================================================================
# Why these values:
# - ACCESS_TOKEN_LIFETIME (15m): Balances security vs usability. Too short
#   (1m) causes constant refresh. Too long (24h) defeats the purpose.
# - REFRESH_TOKEN_LIFETIME (7d): Long enough to avoid re-login on weekly use.
# - ALGORITHM: HS256 is sufficient for single-server. RS256 is for multi-service.
# - ISSUER: Identifies our API in the token. Useful for token validation
#   if the token is ever inspected by another service.

ACCESS_TOKEN_LIFETIME = timedelta(minutes=15)
REFRESH_TOKEN_LIFETIME = timedelta(days=7)
ALGORITHM = "HS256"
TOKEN_ISSUER = "blog-api"


# =============================================================================
# Token creation
# =============================================================================
def create_access_token(user_id: int) -> str:
    """Create a short-lived access token.

    The payload contains:
    - sub: Subject (user ID). Standard JWT claim.
    - exp: Expiration time. Django's SECRET_KEY signs this.
    - iat: Issued at. Used for token age validation.
    - iss: Issuer. Identifies our API.
    - type: Distinguishes access from refresh tokens.
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),  # PyJWT 2.x requires sub to be a string
        "exp": now + ACCESS_TOKEN_LIFETIME,
        "iat": now,
        "iss": TOKEN_ISSUER,
        "type": "access",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def create_refresh_token(user_id: int) -> str:
    """Create a long-lived refresh token.

    Same structure as access token but with different lifetime and type.
    The refresh token is used to obtain new access tokens without
    re-authenticating (entering username/password again).
    """
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),  # PyJWT 2.x requires sub to be a string
        "exp": now + REFRESH_TOKEN_LIFETIME,
        "iat": now,
        "iss": TOKEN_ISSUER,
        "type": "refresh",
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)


def decode_token(token: str, expected_type: str = "access") -> dict | None:
    """Decode and validate a JWT token.

    Returns the payload dict if valid, None if invalid.
    Validates: signature, expiration, issuer, token type.

    Why return None instead of raising: The caller needs to return a 401
    response. Raising exceptions would require try/except at every call site.
    Returning None keeps the logic simple.
    """
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[ALGORITHM],
            issuer=TOKEN_ISSUER,
        )
    except jwt.ExpiredSignatureError:
        logger.warning("Token expired")
        return None
    except jwt.InvalidTokenError as e:
        logger.warning("Invalid token: %s", e)
        return None

    if payload.get("type") != expected_type:
        logger.warning(
            "Token type mismatch: expected=%s got=%s",
            expected_type,
            payload.get("type"),
        )
        return None

    # Normalize sub to int (PyJWT 2.x stores sub as string)
    sub = payload.get("sub")
    if sub is not None:
        try:
            payload["sub"] = int(sub)
        except (ValueError, TypeError):
            logger.warning("Invalid sub claim: %s", sub)
            return None

    return payload


# =============================================================================
# HttpBearer auth class for django-ninja
# =============================================================================
class JWTAuth(HttpBearer):
    """JWT authentication using django-ninja's HttpBearer.

    How it works:
    - django-ninja extracts the Bearer token from the Authorization header.
    - Calls our authenticate() method with the request and token.
    - If authenticate() returns a user, it's stored on request.auth.
    - If authenticate() returns None, ninja returns 401 automatically.
    - Endpoints use `auth=JWTAuth()` to require authentication.

    Why HttpBearer over custom dependency:
    - HttpBearer is django-ninja's built-in auth mechanism.
    - It handles the 401 response automatically (no need for JsonResponse).
    - It integrates with ninja's schema generation (OpenAPI docs show the lock icon).
    - It's the standard pattern that other django-ninja developers expect.

    Usage:
        @router.post("/posts", auth=JWTAuth())
        def create_post(request, payload: PostCreateIn):
            user = request.auth  # The authenticated User object
            ...
    """

    def authenticate(self, request, token: str) -> User | None:
        """Validate the JWT token and return the user.

        Returns User if valid, None if invalid (triggers 401).
        The returned User is stored on request.auth for the endpoint to use.
        """
        payload = decode_token(token, expected_type="access")
        if payload is None:
            return None

        user_id = payload.get("sub")
        if user_id is None:
            return None

        try:
            return User.objects.get(pk=user_id)
        except User.DoesNotExist:
            logger.warning("User %s not found (token valid but user deleted)", user_id)
            return None


# Singleton instance for use in routers and endpoints.
# Why a singleton: The auth logic is stateless. Creating a new instance
# per request wastes memory. One instance shared across all endpoints.
jwt_auth = JWTAuth()


# =============================================================================
# Password verification helper
# =============================================================================
def authenticate_user(username: str, password: str) -> User | None:
    """Authenticate a user by username and password.

    Returns the User object if valid, None if invalid.
    Why not raise exceptions: Same reason as decode_token -- returning None
    keeps the caller simple and avoids exception-driven control flow.
    """
    try:
        user = User.objects.get(username=username)
    except User.DoesNotExist:
        # Use the same hash computation to prevent user enumeration.
        # Without this, an attacker could distinguish "user not found" from
        # "wrong password" by timing the response (hash computation takes ~100ms).
        from django.contrib.auth.hashers import make_password
        make_password(password)  # Waste time to equalize response time
        return None

    if not user.check_password(password):
        return None

    return user
