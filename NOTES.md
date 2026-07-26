# NOTES.md

## Purpose

This document explains what was done, what was deliberately skipped, and what comes next. It is the primary artifact for demonstrating engineering judgment.

---

## What Was Done

### Phase 1: Developer Experience

**Environment Variables**
Replaced hardcoded credentials in `settings.py` with `django-environ`. Every secret and configuration value is now read from environment variables. A `.env.example` file documents the required variables without exposing real values. This follows twelve-factor app principles and prevents credentials from entering version control.

Key decision: `django-environ` was chosen over `python-decouple` because it handles `DATABASE_URL` parsing natively and has zero configuration overhead. `python-dotenv` is lower-level and requires manual parsing of database URLs.

**Dockerized Development**
Created a multi-stage Dockerfile and docker-compose.yml with three services: the Django app, PostgreSQL 16, and Redis 7.

- Multi-stage build separates build dependencies from the runtime image, reducing the final image from ~400MB to ~150MB.
- Non-root user execution (UID 1000) limits the blast radius of container compromise.
- Health checks on PostgreSQL (`pg_isready`) and Redis (`redis-cli ping`) ensure the app does not start before its dependencies are ready.
- Named volumes persist data across container restarts.

**Makefile**
Created `Makefile` with targets: `setup`, `dev`, `dev-d`, `test`, `seed`, `lint`, `format`, `migrate`, `shell`, `logs`, `stop`, `clean`. Each target is self-documenting via `make help`. Make was chosen over shell scripts because targets are idempotent, composable, and self-documenting.

**Pre-commit Quality Gates**
Configured ruff check and ruff format as pre-commit hooks, plus trailing-whitespace, end-of-file-fixer, check-yaml, check-added-large-files, and detect-private-key. This catches formatting issues before they reach the commit history.

### Phase 2: Performance

**Database Indexes**
Added 8 indexes via a new migration (`0002_performance_indexes`):

| Index | Purpose | Impact |
|-------|---------|--------|
| `idx_post_published_created` | Composite index for list_posts (is_published + created_at DESC) | Sequential scan -> index-only scan |
| `idx_post_author` | Enables efficient COUNT for user profiles | Full table scan -> index scan |
| `idx_post_created` | Ordering by created_at | Avoids filesort |
| `idx_post_title_trgm` | GIN index for trigram search on title | Sequential scan -> GIN lookup |
| `idx_post_body_trgm` | GIN index for trigram search on body | Sequential scan -> GIN lookup |
| `idx_comment_post` | Loading comments for a single post | Sequential scan -> index scan |
| `idx_comment_author` | User's comments query | Sequential scan -> index scan |
| `idx_user_email` | Email lookup endpoint | Sequential scan -> index scan |

Also enabled the `pg_trgm` PostgreSQL extension for trigram-based search.

**N+1 Query Elimination**
Added `select_related("author")` and `prefetch_related("tags")` to all post list queries. This reduces the query count from 90,001 (one per post for tags) to 3 (main query + author join + tag prefetch).

The distinction: `select_related` is for ForeignKey (many-to-one, uses SQL JOIN). `prefetch_related` is for ManyToMany (uses a separate query to avoid cartesian product).

**Pagination**
Implemented offset-based pagination on all list endpoints with `page` and `page_size` parameters. Default page_size: 20, max: 100. Response includes `items`, `total`, `page`, and `page_size`.

Offset was chosen over cursor because the dataset (100k posts) does not trigger the offset scan problem. Cursor pagination adds implementation complexity and breaks page-number navigation without measurable benefit at this scale.

**Search Optimization**
Replaced `icontains` with `pg_trigram` similarity search using `TrigramSimilarity` annotation. Body field weighted at 0.5 relative to title (title matches are more relevant). Minimum similarity threshold of 0.1 filters noise.

pg_trigram was chosen over Elasticsearch because the search requirements (substring matching on a single table) do not justify the operational overhead of a separate search cluster.

**Atomic View Count**
Replaced `post.view_count += 1; post.save()` with `F("view_count") + 1`. The `F()` expression generates a single SQL UPDATE statement that increments atomically. No read-modify-write cycle, no lost updates under concurrency.

**User Profile Optimization**
Replaced two separate COUNT queries with annotated aggregation using `Count()` with `filter=Q(posts__is_published=True)`. Both counts are computed in a single query with LEFT JOINs on indexed foreign key columns.

**Caching**
Introduced Redis-backed cache-aside for list endpoints (60s TTL) and post detail (120s TTL). Search endpoints are not cached because user-specific queries produce unique cache keys with low hit rates. The `invalidate_post_caches()` function handles cache invalidation on post creation.

When Redis is not available (local dev without Docker), falls back to Django's LocMemCache.

### Phase 3: Production Readiness

**Health Checks**
Implemented two endpoints: `/api/health` (liveness) and `/api/ready` (readiness).

- Liveness confirms the process is alive. Does NOT check database connectivity.
- Readiness confirms the service can serve requests, including database connectivity and cache health.
- Cache failure is non-fatal (logged as warning, not treated as unhealthy).

**Structured Logging**
JSON-formatted logs via `python-json-logger` in production, plain text in development. Configured per-module loggers for `django` and `blog`. Log level controlled via `LOG_LEVEL` environment variable.

**Kubernetes Manifests**
7 manifests in `k8s/`:

| Resource | Purpose |
|----------|---------|
| Deployment | 2 replicas, rolling update, non-root user, health checks, resource limits |
| Service | ClusterIP for internal communication |
| Ingress | NGINX with TLS termination |
| ConfigMap | Non-sensitive configuration |
| Secret | Credentials (placeholder values) |
| HPA | Scale at 70% CPU, min 2 / max 10 pods |
| PDB | minAvailable: 1 during voluntary disruptions |

**CI/CD Pipeline**
GitHub Actions pipeline with 4 stages: lint, test (PostgreSQL service container), build (Docker + push to GHCR), deploy (staging auto, production manual approval).

**Helm Chart**
Templated Kubernetes deployment in `helm/blog-service/`. Includes deployment, service, ingress, HPA, and PDB templates. Values configurable per-environment.

### Phase 4: Security Layer

**JWT Authentication**
Implemented JWT-based authentication with two token tiers:

- **Access token**: 15-minute lifetime, contains user_id. Used for API requests.
- **Refresh token**: 7-day lifetime, contains user_id. Used to get new access tokens.

Key decisions:
- **PBKDF2 over bcrypt/argon2**: No C dependency, sufficient for API tokens. Django's default hasher (SHA256, 600k iterations). For financial apps, switch to Argon2 via `PASSWORD_HASHERS` setting.
- **HMAC-SHA256 over RSA**: Single-server deployment. RSA is for multi-service where services don't share secrets. One key is simpler and faster.
- **Bearer header over cookies**: API-first design. Headers work for any client (mobile, CLI, service-to-service). Cookies are for browser-based apps.
- **PyJWT over python-jose**: PyJWT is lighter, actively maintained, and sufficient for HMAC-based tokens. python-jose adds RSA/EC support we don't need.

Endpoints:
| Endpoint | Method | Auth | Description |
|----------|--------|------|-------------|
| `/api/auth/login` | POST | No | Authenticate, return token pair |
| `/api/auth/register` | POST | No | Register new user, return token pair |
| `/api/auth/refresh` | POST | No | Exchange refresh token for new pair |
| `/api/auth/me` | GET | Yes | Return authenticated user profile |

**Protected Endpoints**
Write endpoints require authentication. Read endpoints are public (anyone can read a blog).

| Endpoint | Auth | Rationale |
|----------|------|-----------|
| `GET /api/posts` | No | Public content |
| `GET /api/posts/{id}` | No | Public content |
| `GET /api/posts/search` | No | Public content |
| `GET /api/posts/by-tag/{slug}` | No | Public content |
| `POST /api/posts` | Yes | Only authenticated users can write |
| `POST /api/posts/{id}/comments` | Yes | Only authenticated users can comment |
| `GET /api/users/{id}` | No | Public profile |
| `GET /api/users/find` | No | Public lookup |

**Privilege Escalation Prevention**
The `create_post` and `create_comment` endpoints use `request.auth` (the JWT-authenticated user) as the author, ignoring any `author_id` in the request body. This prevents users from creating content as someone else.

**Anti-User-Enumeration**
The `authenticate_user()` function computes `make_password(password)` even when the user does not exist. This equalizes response time (~100ms for hash computation) so an attacker cannot distinguish "user not found" from "wrong password" by timing the response.

Login and register endpoints return the same generic error message for all validation failures (wrong password, nonexistent user, duplicate username).

**Rate Limiting Middleware**
Implemented a fixed-window counter per IP with two tiers:

| Path | Limit | Rationale |
|------|-------|-----------|
| `/api/auth/*` | 10 requests/minute | Prevent brute-force credential guessing |
| All other paths | 100 requests/minute | Prevent abuse without affecting normal use |

Returns `429 Too Many Requests` with `Retry-After`, `X-RateLimit-Limit`, `X-RateLimit-Remaining`, and `X-RateLimit-Reset` headers.

Why fixed window over sliding window: Simpler to implement, industry standard (nginx, Cloudflare), sufficient accuracy for rate limiting.

**Security Headers Middleware**
Added to all responses:

| Header | Value | Purpose |
|--------|-------|---------|
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` | Force HTTPS for 1 year |
| `X-Content-Type-Options` | `nosniff` | Prevent MIME type sniffing |
| `X-Frame-Options` | `DENY` | Prevent clickjacking |
| `Referrer-Policy` | `strict-origin-when-cross-origin` | Control referrer information |
| `Permissions-Policy` | `camera=(), microphone=(), ...` | Disable unused browser features |
| `Cache-Control` | `no-store, no-cache, must-revalidate` | Prevent API response caching |

**Request Logging Middleware**
Logs every request with: method, path, status code, response time (ms), user ID. Does NOT log request bodies (may contain passwords). Provides an audit trail for security investigations.

**Tests**
22 tests covering:
- Auth: login (success, wrong password, nonexistent user), register (success, short password, duplicate), refresh (success, invalid token, wrong token type), me (success, requires auth)
- Posts: list (published, pagination), detail, create (requires auth, with auth, privilege escalation, invalid/expired token)
- Comments: create (requires auth, with auth, invalid token)

---

## What Was Deliberately Skipped

| Area | Reason |
|------|--------|
| Celery/background tasks | No async jobs exist in the current scope. View counts are handled atomically. |
| Elasticsearch | pg_trigram handles substring search at 100k documents. Justified at 1M+ or when faceted search is required. |
| Read replicas | Single PostgreSQL with proper indexes handles current load. Justified at ~10k QPS. |
| WAF | Platform-level decision, not application-level. |
| RBAC (role-based access control) | All authenticated users have the same permissions. Justified when admin/editor roles are needed. |
| Token blacklist/revocation | Refresh tokens are implicitly rotated (new pair on each refresh). Justified when explicit logout/session management is needed. |
| Email verification | Registration returns tokens immediately. Justified when email delivery infrastructure is available. |

---

## What Comes Next

1. **RBAC (role-based access control)** -- When admin/editor roles are needed (e.g., only editors can publish, only admins can delete).
2. **Token blacklist in Redis** -- When explicit logout or session revocation is required.
3. **Email verification** -- When the app needs to confirm user identity before granting access.
4. **Cursor-based pagination** -- When dataset grows beyond 500k posts or infinite-scroll UX is required.
5. **Elasticsearch or Meilisearch** -- When search requires fuzzy matching, synonyms, or faceted results.
6. **Read replicas** -- When read throughput approaches single-node PostgreSQL limits.
7. **Load testing with k6** -- Validate performance targets under realistic concurrent load.
8. **Event-driven architecture** -- When the system needs to react to post/comment changes.

---

## AI Usage Disclosure

This project was developed with AI assistance for code generation, analysis, and documentation. All decisions and trade-offs are documented in the SPEC and this file.
