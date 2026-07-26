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

---

## What Was Deliberately Skipped

| Area | Reason |
|------|--------|
| Authentication/Authorization | Challenge explicitly excludes implementation. Design documented in SPEC section 7. |
| Celery/background tasks | No async jobs exist in the current scope. View counts are handled atomically. |
| Elasticsearch | pg_trigram handles substring search at 100k documents. Justified at 1M+ or when faceted search is required. |
| Read replicas | Single PostgreSQL with proper indexes handles current load. Justified at ~10k QPS. |
| Rate limiting | Best handled at infrastructure layer (ingress controller, WAF). |
| WAF | Platform-level decision, not application-level. |

---

## What Comes Next

1. **JWT-based authentication with RBAC** -- Required before user-facing deployment.
2. **Cursor-based pagination** -- When dataset grows beyond 500k posts or infinite-scroll UX is required.
3. **Elasticsearch or Meilisearch** -- When search requires fuzzy matching, synonyms, or faceted results.
4. **Read replicas** -- When read throughput approaches single-node PostgreSQL limits.
5. **Load testing with k6** -- Validate performance targets under realistic concurrent load.
6. **Event-driven architecture** -- When the system needs to react to post/comment changes.

---

## AI Usage Disclosure

This project was developed with AI assistance for code generation, analysis, and documentation. All decisions and trade-offs are documented in the SPEC and this file.
