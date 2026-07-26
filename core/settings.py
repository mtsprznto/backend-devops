from pathlib import Path

import environ

# -- Environment ---------------------------------------------------------------
# All configuration is read from environment variables. The .env file is loaded
# in development; in production, variables are injected via Kubernetes Secrets
# or the hosting platform's environment mechanism.

env = environ.Env()

# .env is optional -- in Docker/Kubernetes, variables come from the environment.
# In local development, copy .env.example to .env and fill in the values.
BASE_DIR = Path(__file__).resolve().parent.parent
_env_file = BASE_DIR / ".env"
if _env_file.is_file():
    env.read_env(str(_env_file))

# -- Django Core ---------------------------------------------------------------

SECRET_KEY = env("SECRET_KEY", default="django-insecure-dev-only-change-in-production")

# DEBUG is False by default. Set DEBUG=true in .env for local development.
# In production, this must be False or unset.
DEBUG = env.bool("DEBUG", default=False)

# ALLOWED_HOSTS is comma-separated in the environment variable.
# Example: ALLOWED_HOSTS=localhost,127.0.0.1,api.example.com
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])


# -- Proxy configuration ------------------------------------------------------
# TRUSTED_PROXY_COUNT: Number of reverse proxies between the internet and
# the application. Used by rate limiting to extract the real client IP from
# X-Forwarded-For safely.
#
# - 0 (default): Always use REMOTE_ADDR. XFF is completely ignored.
#   Safe for direct access and development.
# - 1: Behind one proxy (e.g., nginx, ALB). Takes the 2nd-from-last IP.
# - 2: Behind two proxies (e.g., CDN + nginx). Takes the 3rd-from-last IP.
#
# Why this matters: X-Forwarded-For can be spoofed by clients. A client can
# send "X-Forwarded-For: 1.2.3.4" and the app would rate-limit that IP
# instead of the real one. By specifying TRUSTED_PROXY_COUNT, we only trust
# IPs added by our known proxies, not client-injected values.
#
# How to calculate: Count the proxies between the internet and your app.
# Typical setups:
# - Cloudflare + nginx = 2
# - AWS ALB = 1
# - Direct (no proxy) = 0
TRUSTED_PROXY_COUNT = env.int("TRUSTED_PROXY_COUNT", default=0)


# -- Applications --------------------------------------------------------------

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
    "blog",
]

MIDDLEWARE = [
    # Security headers first -- they apply to all responses, including errors.
    "blog.middleware.SecurityHeadersMiddleware",
    # Rate limiting before common middleware -- reject oversized/abusive
    # requests before they reach URL routing or view logic.
    "blog.middleware.RateLimitMiddleware",
    # Request logging after rate limiting -- we don't want to log rejected
    # requests as normal traffic (they'd skew performance metrics).
    "blog.middleware.RequestLoggingMiddleware",
    # Django built-in middleware (order matters):
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "core.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "core.wsgi.application"


# -- Database ------------------------------------------------------------------
# DATABASE_URL follows the dj-database-url format:
#   postgres://USER:PASSWORD@HOST:PORT/DBNAME
# In Docker Compose, this is set to the db service.
# In Kubernetes, this is injected from a Secret.

DATABASES = {
    "default": env.db(
        "DATABASE_URL",
        default="postgres://postgres:postgres@localhost:5432/backend_devops",
    )
}

# Reuse connections across requests instead of opening/closing per request.
# With 4 Gunicorn workers, this keeps 4 connections alive instead of creating
# hundreds per second. PgBouncer is not needed at this scale.
CONN_MAX_AGE = 60


# -- Auth ----------------------------------------------------------------------

# Password hashers -- ordered by preference. Django tries the first one on
# every login. If the stored hash was made by a different hasher, Django
# automatically rehashes with the preferred hasher on successful login.
#
# Why Argon2id first (OWASP 2026 recommendation):
# - Memory-hard: Forces attackers to allocate memory per guess, defeating
#   GPU/ASIC parallelism. RTX 5090 cracks PBKDF2 at 27.7 TH/s but Argon2id
#   at ~980 H/s (28 million x slower).
# - Side-channel resistant: Argon2id = Argon2i (data-independent) +
#   Argon2d (data-dependent) hybrid. Resists both timing and cache attacks.
# - Tunable: m=19 MiB, t=2, p=1 is minimum. m=64 MiB, t=3 for production.
#
# Migration: Existing PBKDF2 hashes are verified on login, then rehashed
# with Argon2id automatically. No downtime, no migration script needed.
# The old PBKDF2 hasher remains as fallback for any remaining old hashes.
#
# References:
# - OWASP Password Storage Cheat Sheet (2026)
# - https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",    # Preferred
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",    # Fallback (existing hashes)
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.BCryptSHA256PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

# Argon2 configuration (OWASP minimums).
# These are conservative defaults. Tune for your hardware:
# - Target: ~250ms per hash on production hardware.
# - Higher m/t = slower = more secure but worse UX.
# - If too slow, reduce t (time cost) before reducing m (memory).
ARGON2_DEFAULT_HASHES = 2       # Number of Argon2id iterations
ARGON2_DEFAULT_MEMORY_COST = 19456  # 19 MiB in KiB
ARGON2_DEFAULT_PARALLELISM = 1  # Parallel threads

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# -- Security (production) -----------------------------------------------------
# These settings are for deployment behind a reverse proxy (nginx, ALB).
# They enforce HTTPS, prevent cookie theft, and add browser security policies.
# Only effective when DEBUG=False.

# Force HTTPS redirect. All HTTP requests are redirected to HTTPS.
# Only effective over HTTPS (reverse proxy terminates TLS).
SECURE_SSL_REDIRECT = not DEBUG

# Cookies: Secure=True means cookies are only sent over HTTPS.
# Without this, session cookies could be intercepted over HTTP.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG

# Prevent browsers from MIME-sniffing responses.
# Complements the X-Content-Type-Options header set by middleware.
SECURE_CONTENT_TYPE_NOSNIFF = True

# HSTS: Tell browsers to only use HTTPS for 2 years.
# Complements the Strict-Transport-Security header set by middleware.
SECURE_HSTS_SECONDS = 63072000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
SECURE_HSTS_PRELOAD = not DEBUG

# Prevent clickjacking via X-Frame-Options (Django built-in).
# Complements the X-Frame-Options header set by middleware.
X_FRAME_OPTIONS = "DENY"

# Cross-origin requests: Restrict to same origin by default.
# This prevents CSRF from external origins.
CROSS_ORIGIN_OPENER_POLICY = "same-origin"
CROSS_ORIGIN_RESOURCE_POLICY = "same-origin"


# -- i18n ----------------------------------------------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = "America/Santiago"
USE_I18N = True
USE_TZ = True


# -- Static files --------------------------------------------------------------

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"


# -- Default primary key field type --------------------------------------------

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# -- Request size limits ------------------------------------------------------
# Prevent DoS via oversized request bodies. Without this limit, an attacker
# can send a multi-GB payload that exhausts memory during parsing.
# 1MB is generous for a blog API (text-based JSON). Adjust if file uploads
# are added later.
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024  # 1 MB
FILE_UPLOAD_MAX_MEMORY_SIZE = DATA_UPLOAD_MAX_MEMORY_SIZE


# -- Redis / Cache -------------------------------------------------------------
# Cache-aside pattern with Redis. Search endpoints are NOT cached because
# user-specific queries produce unique keys with low hit rates.

REDIS_URL = env("REDIS_URL", default=None)

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            "KEY_PREFIX": "blog",
            "TIMEOUT": 60,  # Default TTL: 60 seconds
        }
    }
else:
    # Fallback to in-memory cache when Redis is not available (local dev without
    # Docker). This is NOT suitable for production -- each worker has its own
    # cache and there is no cross-process coherence.
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "blog-cache",
        }
    }


# -- Logging -------------------------------------------------------------------
# Structured JSON logging for production. Plain text for local development.

LOG_LEVEL = env.str("LOG_LEVEL", default="INFO" if not DEBUG else "DEBUG")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "()": "pythonjsonlogger.jsonlogger.JsonFormatter",
            "format": "%(asctime)s %(levelname)s %(name)s %(message)s",
        },
        "verbose": {
            "format": "{asctime} {levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json" if not DEBUG else "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": LOG_LEVEL,
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
        "blog": {
            "handlers": ["console"],
            "level": LOG_LEVEL,
            "propagate": False,
        },
    },
}
