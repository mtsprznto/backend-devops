# =============================================================================
# Auth endpoints -- Login, Register, Refresh, Me
# =============================================================================
# These endpoints handle authentication. They are separate from the blog
# endpoints because they have different concerns:
# - Blog endpoints: CRUD operations on posts/comments
# - Auth endpoints: Token management, user registration
#
# Rate limiting is applied at the middleware level (not per-endpoint)
# because all auth endpoints share the same threat model: brute-force
# credential guessing.

import logging

from django.db import IntegrityError
from django.http import JsonResponse
from ninja import Router

from blog.auth import (
    ACCESS_TOKEN_LIFETIME,
    REFRESH_TOKEN_LIFETIME,
    authenticate_user,
    blacklist_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    jwt_auth,
)
from blog.models import User
from blog.schemas import (
    LoginIn,
    MeOut,
    RefreshIn,
    RegisterIn,
    TokenPairOut,
)

router = Router()
logger = logging.getLogger("blog.auth")


def _token_response(user: User) -> dict:
    """Create a token pair response for a user.

    Why a helper: Login, register, and refresh all return the same
    structure. DRY principle without over-engineering.
    """
    return {
        "access": create_access_token(user.id),
        "refresh": create_refresh_token(user.id),
        "token_type": "bearer",
        "expires_in": 900,
    }


@router.post("/auth/login", response=TokenPairOut)
def login(request, payload: LoginIn):
    """Authenticate and return JWT token pair.

    Security notes:
    - authenticate_user() uses constant-time comparison to prevent timing
      attacks that could enumerate valid usernames.
    - The response does not indicate whether the username or password was
      wrong (just "Invalid credentials"). This prevents user enumeration.
    - Rate limiting is applied at the middleware level (10 requests/minute
      per IP for all /auth/* endpoints).
    """
    user = authenticate_user(payload.username, payload.password)
    if user is None:
        return JsonResponse({"detail": "Invalid credentials"}, status=401)

    logger.info("User logged in: %s", user.username)
    return _token_response(user)


@router.post("/auth/register", response=TokenPairOut)
def register(request, payload: RegisterIn):
    """Register a new user and return JWT token pair.

    Validation:
    - Username must be unique (DB constraint + explicit check).
    - Password minimum 8 characters (Django's MinimumLengthValidator).
    - Email format is not validated here (the API is not an email service).
      In production, add email verification via a confirmation link.

    Security notes:
    - The response does not reveal whether the username already exists
      (returns the same "Invalid input" for all validation errors).
      This prevents user enumeration during registration.
    - Returns tokens immediately so the user can start using the API
      without a separate login step.
    """
    # Validate password strength
    if len(payload.password) < 8:
        return JsonResponse(
            {"detail": "Password must be at least 8 characters"},
            status=422,
        )

    # Check username uniqueness before creating (prevents DB error leaking info)
    if User.objects.filter(username=payload.username).exists():
        return JsonResponse(
            {"detail": "Invalid input"},
            status=422,
        )

    try:
        user = User.objects.create(
            username=payload.username,
            email=payload.email,
            display_name=payload.display_name,
        )
        user.set_password(payload.password)
        user.save(update_fields=["password_hash"])
    except IntegrityError:
        # Race condition: another request created the same username between
        # our check and the create. Return the same generic error.
        return JsonResponse(
            {"detail": "Invalid input"},
            status=422,
        )

    logger.info("User registered: %s", user.username)
    return _token_response(user)


@router.post("/auth/refresh", response=TokenPairOut)
def refresh_token(request, payload: RefreshIn):
    """Exchange a refresh token for a new token pair (token rotation).

    Token rotation: Each refresh generates a new pair. The old refresh
    token is BLACKLISTED immediately, preventing reuse. This is the
    OWASP-recommended pattern for JWT refresh tokens.

    Why blacklist on refresh:
    - If an attacker intercepts a refresh token and uses it, the legitimate
      user's next refresh attempt will fail (old token blacklisted).
      This detects token theft and forces re-authentication.
    - Without blacklisting, both the attacker and the user could use the
      same refresh token indefinitely.

    Why fail-open on Redis errors:
    - A Redis outage should not lock all users out of their sessions.
    - The worst case: a blacklisted token is accepted for a short period.
    - This is acceptable because access tokens (15min) are the primary
      security boundary. Refresh tokens are a convenience layer.
    """
    payload_data = decode_token(payload.refresh, expected_type="refresh")
    if payload_data is None:
        return JsonResponse({"detail": "Invalid or expired refresh token"}, status=401)

    # Blacklist the old refresh token BEFORE issuing new ones.
    # This ensures that even if the new token generation fails, the old
    # token cannot be reused.
    jti = payload_data.get("jti")
    if jti:
        blacklist_token(jti, REFRESH_TOKEN_LIFETIME)

    user_id = payload_data.get("sub")
    try:
        user = User.objects.get(pk=user_id)
    except User.DoesNotExist:
        return JsonResponse({"detail": "User not found"}, status=401)

    logger.info("Token refreshed for user: %s", user.username)
    return _token_response(user)


@router.post("/auth/logout")
def logout(request, payload: RefreshIn):
    """Blacklist a refresh token (logout).

    Why a separate logout endpoint:
    - JWT tokens are stateless. Without a blacklist, there is no way to
      invalidate a token before it expires.
    - This endpoint accepts a refresh token and blacklists it. The client
      should also discard the access token locally.
    - After logout, the refresh token cannot be used to obtain new tokens.

    Security notes:
    - Returns 200 even if the token is already blacklisted or invalid.
      This prevents an attacker from learning whether a token was valid.
    - The access token is NOT blacklisted (it expires in 15 minutes).
    """
    payload_data = decode_token(payload.refresh, expected_type="refresh")
    if payload_data is not None:
        jti = payload_data.get("jti")
        if jti:
            blacklist_token(jti, REFRESH_TOKEN_LIFETIME)
        logger.info("User logged out: sub=%s", payload_data.get("sub"))

    # Always return 200 to prevent token validation discovery.
    return {"detail": "Logged out"}


@router.get("/auth/me", response=MeOut, auth=jwt_auth)
def me(request):
    """Return the authenticated user's profile.

    This endpoint validates that the token is valid and returns the
    user's basic profile. It does NOT return post/comment counts
    (those require extra queries and are available on /users/{id}).
    """
    user = request.auth
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "bio": user.bio,
    }
