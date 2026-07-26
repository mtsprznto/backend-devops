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

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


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
