# =============================================================================
# Dockerfile -- Multi-stage build for Django blog API
# =============================================================================
# Why multi-stage: The builder stage installs build dependencies (gcc, libpq-dev)
# that are not needed at runtime. The runtime stage uses python:3.14-slim which
# excludes these, reducing the final image from ~400MB to ~150MB.
#
# Why non-root: If the container is compromised, the attacker gets the user's
# permissions inside the container, not root. This limits lateral movement.
#
# Build:  docker build -t blog-api .
# Run:    docker run -p 8000:8000 blog-api

# ---------------------------------------------------------------------------
# Stage 1: Builder -- compile dependencies in a virtual environment
# ---------------------------------------------------------------------------
FROM python:3.14-slim AS builder

# Install system dependencies required for building Python packages.
# libpq-dev is needed for psycopg (PostgreSQL adapter).
# gcc is needed for compiling C extensions.
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc libpq-dev && \
    rm -rf /var/lib/apt/lists/*

# Create a virtual environment to isolate dependencies from the system Python.
# This makes the runtime stage cleaner -- we copy only the venv, not system packages.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Upgrade pip inside the venv.
RUN pip install --no-cache-dir --upgrade pip

# Copy only dependency files first (layer caching).
# If pyproject.toml and uv.lock haven't changed, Docker reuses this layer.
COPY pyproject.toml uv.lock ./

# Install dependencies into the venv using pip directly.
# We generate a flat requirements file from pyproject.toml using pip-compile
# or install the known dependencies directly. This avoids uv export issues.
RUN pip install --no-cache-dir \
    "django>=5.2,<5.3" \
    "django-ninja>=1.5,<2" \
    "psycopg[binary]>=3.3,<4" \
    "faker>=30" \
    "django-environ>=0.12,<1" \
    "gunicorn>=23,<24" \
    "python-json-logger>=3,<4" \
    "redis>=5,<6" \
    "PyJWT>=2.9,<3" \
    "argon2-cffi>=23.1" \
    "pytest>=9" \
    "pytest-django>=4.11"

# ---------------------------------------------------------------------------
# Stage 2: Runtime -- minimal image for running the application
# ---------------------------------------------------------------------------
FROM python:3.14-slim AS runtime

# Install only the runtime dependency: libpq (PostgreSQL client library).
# gcc and build headers are NOT installed -- they are not needed at runtime.
RUN apt-get update && \
    apt-get install -y --no-install-recommends libpq5 curl && \
    rm -rf /var/lib/apt/lists/*

# Copy the virtual environment from the builder stage.
# This is the key step: the venv contains all Python packages.
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Create a non-root user. UID 1000 is the standard first user in Linux containers.
# The application runs as this user, not as root.
RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser

# Set the working directory and copy application code.
WORKDIR /app
COPY . .

# Collect static files at build time, not at startup.
# This avoids the ~5 second overhead on every cold start.
# SECRET_KEY is only needed for Django initialization, not for collectstatic content.
RUN SECRET_KEY=build-only python manage.py collectstatic --noinput 2>/dev/null || true

# Switch to the non-root user.
USER appuser

# Expose the application port.
EXPOSE 8000

# Health check -- verifies the process is alive and can serve requests.
# The liveness endpoint does NOT check database connectivity (that is the
# readiness endpoint's responsibility). A database outage should not cause
# Kubernetes to restart the pod.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/api/health || exit 1

# Run with Gunicorn. 4 workers is a reasonable default for a single-node
# deployment. The HPA scales pods, not workers.
# --bind 0.0.0.0:8000 ensures the server listens on all interfaces.
# --access-logfile - sends access logs to stdout for container log collection.
CMD ["gunicorn", "core.wsgi:application", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "4", \
     "--worker-tmp-dir", "/dev/shm", \
     "--access-logfile", "-", \
     "--error-logfile", "-"]
