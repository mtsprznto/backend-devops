# Technical Specification

## Guiding Principle

Every decision in this document has a justification. If a justification is missing, the decision is not ready to implement. A senior engineer does not apply patterns because they exist -- they apply them because the problem demands it, and they can articulate the cost of that choice.

---

## 1. Problem Statement

We have a Django blog API prototype that works for a handful of records. It has 4 models (User, Tag, Post, Comment) and 8 endpoints built with Django 5.2 + django-ninja. The seed command creates 100k posts and 500k comments.

The prototype has three categories of problems that prevent it from functioning in any real environment:

1. **No one can run it without manual setup.** Credentials are hardcoded, there is no container configuration, and environment setup requires installing PostgreSQL, Python 3.14, and running migrations by hand.

2. **The endpoints collapse under the seeded data volume.** The list endpoint serializes 90k objects into memory. Every query triggers N+1 database roundtrips. The search endpoint performs full table scans. There are no indexes beyond primary keys.

3. **There is no deployment path.** No Dockerfile, no health checks, no CI/CD, no structured logging, no metrics. There is no way to operate this service in production.

This specification defines how to resolve each category, why each solution was chosen over alternatives, and what trade-offs are accepted.

---

## 2. Current State Analysis

### 2.1 What Exists

```
Django 5.2 + django-ninja 1.5
PostgreSQL 16 (hardcoded credentials in settings.py)
Python 3.14 (uv + mise)
No authentication, no pagination, no caching, no deployment config
3 smoke tests (pytest-django)
```

### 2.2 Identified Problems and Why They Matter

| Problem | Why It Matters | Severity |
|---------|---------------|----------|
| `list_posts` returns all 90k published posts with no pagination | Serializes entire table into memory. A single request can consume hundreds of MB. Under concurrent load, this exhausts worker memory and blocks all other requests. | Critical |
| N+1 queries on `post.tags.all()` inside serialization loop | For 90k posts, this triggers 90k additional SELECT queries. A single list request generates 90k+ database roundtrips. PostgreSQL connection is saturated for seconds. | Critical |
| `search_posts` uses `icontains` on title and body | `icontains` translates to `LIKE '%term%'` which cannot use B-tree indexes. PostgreSQL performs a sequential scan on every row. With 100k posts, this is a full table scan on every search request. | High |
| `view_count` incremented via `post.save()` | Read-modify-write without atomicity. Under concurrent reads, two requests can both read view_count=100, both write 101. One increment is silently lost. This is a data correctness bug, not just a performance issue. | High |
| No database index on `is_published`, `created_at`, `author_id`, `email` | Every filtered query performs a sequential scan. The `is_published` filter alone is hit on every list and search endpoint. | High |
| Two separate COUNT queries for user post/comment counts | Each COUNT scans the full table. With 100k posts and 500k comments, this adds 600k row scans to every user profile request. | Medium |
| Credentials hardcoded in `settings.py` | Cannot deploy without modifying source code. Violates twelve-factor app. Any developer who clones the repo must manually edit settings before running. | High |
| No Docker or container configuration | Inconsistent development environments. "Works on my machine" is the default state. Onboarding a new developer takes hours instead of minutes. | High |
| No health checks | Kubernetes cannot determine if the service is alive or ready. Failed pods are not restarted. Traffic is sent to pods that cannot serve requests. | High |
| No structured logging | When something fails in production, there is no structured data to query. Debugging requires SSH access and log file grep. | High |
| `ALLOWED_HOSTS = ["*"]` | Accepts requests with any Host header. Enables HTTP Host header attacks. In production, this must be restricted to known domains. | Medium |

### 2.3 Data Volume

| Entity | Count | Distribution |
|--------|-------|-------------|
| Users | 1,000 | Top 10 authors hold 30% of posts |
| Tags | 50 | 5 high-traffic (python, django, postgres, devops, sre) |
| Posts | 100,000 | 90% published, 50% from last 180 days |
| Comments | 500,000 | Top 1% of posts hold 50% of comments |
| Post-Tag relations | ~300,000 | Average 3 tags per post |

This distribution is intentional. It models real-world power-law patterns where a small number of posts attract most engagement. Solutions must perform well on both the hot path (popular posts) and the long tail (obscure posts with few comments).

---

## 3. Phase 1 -- Developer Experience

**Goal:** A developer clones the repository and runs the full stack with a single command. No manual database setup, no credential editing, no "install this first" instructions.

### 3.1 Environment Variable Management

**What:** Replace hardcoded credentials with environment variables using `django-environ`.

**Why this library:** `django-environ` is purpose-built for Django. It handles `DATABASE_URL` parsing natively, supports `.env` file loading, and has zero configuration overhead. Alternatives like `python-decouple` require explicit type declarations for each variable. `python-dotenv` is lower-level and requires manual parsing of database URLs.

**Why this matters:** Twelve-factor app mandates strict separation of config from code. Credentials in source code end up in git history, in developer laptops, in CI logs. Environment variables are the minimum viable version of this principle.

```python
# settings.py
import environ
env = environ.Env()
environ.Env.read_env(os.path.join(BASE_DIR, ".env"))

SECRET_KEY = env("SECRET_KEY")
DEBUG = env.bool("DEBUG", default=False)
DATABASES = {"default": env.db("DATABASE_URL")}
```

**.env.example** documents every required variable without exposing real values.

### 3.2 Containerized Development

**What:** Dockerfile (multi-stage) + docker-compose.yml with app, PostgreSQL, and Redis services.

**Why multi-stage build:** The builder stage installs build dependencies (gcc, libpq-dev) that are not needed at runtime. The runtime stage uses `python:3.14-slim` which excludes these. Result: ~150MB image vs ~400MB with build tools included. Smaller images pull faster in CI and in Kubernetes, and reduce attack surface.

**Why non-root user:** If the container is compromised, the attacker gets root access inside the container. Running as non-root limits lateral movement. This is a baseline security practice, not an optimization.

**Why Redis in the compose stack:** Redis is required for the caching layer in Phase 2. Including it in the development stack ensures developers test against the same infrastructure as production. It also validates cache configuration early.

**Why health checks in compose:** Docker health checks enable `depends_on: condition: service_healthy`. The app container waits for PostgreSQL to accept connections before starting. Without this, Django migrations fail on first boot because the database is not ready.

```yaml
# docker-compose.yml (key decisions documented)
services:
  app:
    build:
      context: .
      target: runtime    # Multi-stage: skip build deps
    user: "1000:1000"    # Non-root
    depends_on:
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    environment:
      - DATABASE_URL=postgres://postgres:postgres@db:5432/backend_devops
      - REDIS_URL=redis://redis:6379/0

  db:
    image: postgres:16-alpine
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 3s
      retries: 5
    volumes:
      - pgdata:/var/lib/postgresql/data  # Persist across restarts

  redis:
    image: redis:7-alpine
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 5
```

### 3.3 Pre-commit Quality Gates

**What:** `pre-commit` with ruff check and ruff format.

**Why pre-commit over CI-only linting:** CI catches issues after commit. Pre-commit catches them before. The feedback loop is seconds instead of minutes. More importantly, it prevents formatting commits from polluting git history -- a developer's formatting fix does not appear as a separate commit that reviewers must ignore.

**Why ruff over black + flake8 + isort:** Ruff replaces all three tools in a single binary. It is written in Rust and runs 10-100x faster than Python-based linters. The existing `pyproject.toml` already configures ruff with rules E, F, I, UP, B. Pre-commit enforces consistency without adding new tooling.

### 3.4 Make Targets

**What:** `Makefile` with `setup`, `dev`, `test`, `seed` targets.

**Why Make over shell scripts:** Make targets are self-documenting (`make help`), idempotent (rerunning `make setup` does not break), and composable (`make setup && make seed`). Shell scripts require remembering flags and paths. Make targets encode the team's shared workflow.

---

## 4. Phase 2 -- Performance

**Goal:** All read endpoints respond in under 100ms with the seeded dataset (100k posts, 500k comments). Every optimization is justified by a specific bottleneck, not by general "best practices."

### 4.1 Database Indexes

**What:** Composite and single-column indexes on hot query paths.

**Why each index exists:**

```sql
-- Without this index, every call to list_posts scans 100k rows.
-- With it, PostgreSQL uses an index-only scan for the is_published filter
-- and avoids a filesort for the created_at ordering.
CREATE INDEX idx_post_published_created
  ON blog_post (is_published, created_at DESC);

-- Without this, searching for a user by email is a sequential scan.
-- Email lookup happens on every "find user" API call.
CREATE UNIQUE INDEX idx_user_email
  ON blog_user (email);

-- Without this, counting a user's posts scans the full posts table.
-- This index enables an index-only scan for the COUNT query.
CREATE INDEX idx_post_author
  ON blog_post (author_id);

-- The search endpoint uses icontains which translates to LIKE '%term%'.
-- A B-tree index cannot accelerate LIKE with a leading wildcard.
-- pg_trgm + GIN index enables trigram-based similarity search.
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE INDEX idx_post_title_trgm
  ON blog_post USING gin (title gin_trgm_ops);
CREATE INDEX idx_post_body_trgm
  ON blog_post USING gin (body gin_trgm_ops);
```

**Why pg_trigram over Elasticsearch:** Elasticsearch provides full-text search with tokenization, stemming, relevance scoring, and faceted results. It is also a separate cluster to operate, monitor, and scale. At 100k documents with simple substring search, pg_trigram provides sufficient performance with zero additional infrastructure. The decision boundary is: if the search requirements grow to include fuzzy matching, synonyms, or relevance tuning, Elasticsearch becomes justified. Today they do not.

**Why not use Django's `SearchVector`:** `SearchVector` uses PostgreSQL's built-in full-text search which requires language-specific stemming and tsvector/tsquery. It is designed for natural language queries ("find documents about machine learning"), not substring matching ("find posts containing 'django'"). The current API uses `icontains` semantics, and users expect substring matching. `pg_trigram` preserves that semantic while making it fast.

### 4.2 Query Optimization

**`list_posts` -- eliminating N+1**

**Current behavior:** For each post in the result set, Django executes:
1. `SELECT * FROM blog_post WHERE is_published=true` (the main query)
2. `SELECT * FROM blog_tag WHERE id IN (SELECT tag_id FROM blog_post_tags WHERE post_id=X)` (per post)

With 90k posts, this is 1 main query + 90k tag queries = 90,001 database roundtrips.

**Fix:** `select_related("author")` performs a SQL JOIN for the FK relationship (one query). `prefetch_related("tags")` performs a single reverse lookup for all tags across all posts (one query). Total: 3 queries regardless of result size.

```python
posts = (
    Post.objects
    .filter(is_published=True)
    .select_related("author")          # JOIN blog_user (1 query)
    .prefetch_related("tags")          # Single reverse lookup (1 query)
    .order_by("-created_at")
)
```

**Why `select_related` for author but `prefetch_related` for tags:** Author is a ForeignKey (many-to-one). A JOIN is efficient because each post has exactly one author. Tags is ManyToMany. A JOIN would produce a cartesian product (post x tags), inflating rows. `prefetch_related` issues a separate query and maps results in Python, which is correct for M2M relationships.

**`search_posts` -- replacing full table scan**

**Current behavior:** `icontains` on `title` and `body` generates `WHERE title ILIKE '%term%' OR body ILIKE '%term%'`. PostgreSQL cannot use any index for leading-wildcard LIKE. Result: sequential scan on 100k rows per search request.

**Fix:** `TrigramSimilarity` annotation with a minimum threshold. PostgreSQL uses the GIN index on trigrams to narrow candidates, then computes actual similarity for ranking.

```python
from django.contrib.postgres.search import TrigramSimilarity

posts = (
    Post.objects
    .filter(is_published=True)
    .annotate(
        similarity=(
            TrigramSimilarity("title", query)
            + TrigramSimilarity("body", query) * 0.5
        )
    )
    .filter(similarity__gt=0.1)
    .order_by("-similarity")
)
```

**Why body similarity is weighted at 0.5:** Title matches are more relevant than body matches. A post titled "Django Performance" is a better match for "django performance" than a post titled "My Year" with "django performance" buried in paragraph 10. The 0.5 weight reflects this without requiring a full relevance scoring engine.

**Why threshold 0.1:** Below 0.1, results include noise (single-character trigram matches). Above 0.2, results miss legitimate partial matches. 0.1 is the empirically tested minimum for useful results. This threshold should be tunable via environment variable in production.

**`get_post` -- fixing race condition**

**Current behavior:**
```python
post = Post.objects.get(pk=post_id)
post.view_count += 1  # READ: view_count = 100
# ... context switch, another request reads 100, writes 101
post.save()           # WRITE: view_count = 101 (should be 102)
```

Two concurrent requests both read view_count=100, both increment to 101, both save. One increment is lost.

**Fix:**
```python
Post.objects.filter(pk=post_id).update(view_count=F("view_count") + 1)
```

`F()` generates `UPDATE ... SET view_count = view_count + 1` which is atomic at the database level. The increment happens inside a single SQL statement. No read-modify-write cycle.

**Why not use Redis or a queue for view counts:** The current data model stores view_count on the Post row. Changing this requires a schema change, a migration, and a cache invalidation strategy. For a blog with 100k posts and moderate traffic, atomic SQL updates are sufficient. Redis-based counters are justified when write volume exceeds what PostgreSQL can handle (thousands of increments per second per post). That threshold is not relevant here.

**`_user_detail` -- reducing COUNT queries**

**Current behavior:** `user.posts.count()` and `user.comments.count()` each execute a `SELECT COUNT(*)` query. With 100k posts and 500k comments, each COUNT scans the full table.

**Fix:** Use `annotate()` with `Count` to compute both counts in a single query with LEFT JOINs.

```python
from django.db.models import Count, Q

user = (
    User.objects
    .annotate(
        post_count=Count("posts", filter=Q(posts__is_published=True)),
        comment_count=Count("comments"),
    )
    .get(pk=user_id)
)
```

This generates a single query with two LEFT JOINs and two COUNT expressions. PostgreSQL evaluates both counts in a single pass over the indexed foreign key columns.

### 4.3 Pagination

**What:** Offset-based pagination with page and page_size parameters.

**Why offset over cursor-based:** Cursor-based pagination uses a cryptographic token encoding the last seen value. It avoids the "offset scan" problem where PostgreSQL must skip N rows before returning results. However, cursor pagination breaks "page 47" jumps and makes the `total` count expensive to compute. For 100k posts with 20 per page, offset pagination skips at most 100k rows, which PostgreSQL handles in under 10ms with a proper index. Cursor pagination becomes necessary above 1M rows or when users need infinite scroll with real-time inserts.

**Response format:**

```json
{
  "items": [...],
  "meta": {
    "total": 90000,
    "page": 1,
    "page_size": 20,
    "total_pages": 4500
  }
}
```

**Why include total_pages:** Clients need to know the dataset size for UI rendering (pagination controls, progress indicators). Without total, the client cannot determine when the user has reached the end.

### 4.4 Caching

**What:** Redis-backed cache-aside pattern for list endpoints.

**Why cache-aside over write-through:** Write-through caches update the cache on every write. For a blog where reads outnumber writes 100:1, write-through adds write latency on every post creation/update. Cache-aside only reads from cache and populates on miss. Writes go directly to the database. The trade-off is a brief window (TTL) where stale data is served. For a blog, 60 seconds of staleness is acceptable.

**What gets cached and what does not:**

| Endpoint | Cached | Why |
|----------|--------|-----|
| `list_posts` | Yes (60s TTL) | Read-heavy, high fan-out, staleness acceptable |
| `get_post` | Yes (120s TTL) | Read-heavy, longer TTL because post detail changes infrequently |
| `posts_by_tag` | Yes (60s TTL) | Similar pattern to list_posts |
| `search_posts` | No | User-specific queries produce unique cache keys with low hit rates. Caching adds complexity without measurable benefit. |

**Why not cache user profiles:** User profiles are low-traffic endpoints. The COUNT queries are optimized with annotations. Caching adds invalidation complexity (when does a user's post count change? When they publish or delete a post). The ROI does not justify the operational cost.

### 4.5 Connection Pooling

**What:** Configure `CONN_MAX_AGE` in Django settings to reuse database connections across requests.

**Why:** Each new database connection in PostgreSQL costs ~10ms of fork time and ~10MB of memory. Without connection pooling, every Django request opens a new connection and closes it after. With Gunicorn running 4 workers and 100 requests/second, this creates 400 connections/second. `CONN_MAX_AGE` keeps connections alive between requests, reducing connection churn to the pool size (4-8 connections).

**Why not PgBouncer:** PgBouncer is a external connection pooler that sits between Django and PostgreSQL. It is justified when the number of application workers exceeds what PostgreSQL can handle (PostgreSQL's `max_connections` is typically 100-200). With 4 Gunicorn workers, Django's built-in connection reuse is sufficient. PgBouncer adds operational complexity (another service to deploy, monitor, and debug).

---

## 5. Phase 3 -- Production Readiness

**Goal:** The service can be deployed to a Kubernetes cluster with automated CI/CD, health monitoring, and structured observability.

### 5.1 Container Configuration

**What:** Multi-stage Dockerfile with runtime optimization.

**Why Gunicorn over Uvicorn:** Django is a WSGI framework. Running it under Uvicorn (ASGI server) requires either `asgiref` adapters or migrating views to async. Neither is in scope. Gunicorn is the standard WSGI server for Django with mature worker management (preforking, graceful restarts, worker recycling).

**Why 4 workers:** Gunicorn workers are process-based. Each worker handles one request at a time. With 4 workers, the service handles 4 concurrent requests. More workers require more memory (each worker loads the Django process, ~100MB). Fewer workers create a bottleneck under load. 4 is a reasonable default for a single-node deployment. The HPA (below) scales pods, not workers.

**Why collectstatic in the Dockerfile:** Static files (CSS, JS, admin assets) must be collected before serving. Running `collectstatic` at build time means the image is ready to serve requests immediately. Running it at startup adds ~5 seconds to cold starts.

### 5.2 Kubernetes Deployment

**Why 2 minimum replicas:** A single pod is a single point of failure. If the pod crashes, restarts, or is evicted for node maintenance, the service is unavailable. Two pods ensure that at least one pod is always serving traffic during rolling updates and pod failures.

**Why PodDisruptionBudget with minAvailable: 1:** During Kubernetes cluster upgrades, the cluster controller evicts pods to drain nodes. Without a PDB, all pods can be evicted simultaneously. `minAvailable: 1` ensures at least one pod remains running during voluntary disruptions.

**Why HorizontalPodAutoscaler at 70% CPU:** The HPA scales pods based on resource utilization. At 70% CPU, the service has headroom to handle traffic spikes before the new pod is ready (which takes ~30 seconds for cold start). At 90%, the service is already degraded before scaling. At 50%, the HPA over-provisions and wastes resources.

**Health check design:**

- `/api/health` (liveness): Returns 200 if the process is alive. Does NOT check database connectivity. If the database is unreachable, the process is still alive -- it should not be killed and restarted (liveness restart does not fix database issues).

- `/api/ready` (readiness): Returns 200 only if the process can serve requests (database connection works, migrations are current). If readiness fails, Kubernetes stops routing traffic to this pod. This is the correct response to a database outage -- the pod stops receiving requests instead of returning 500s.

**Why separate health and ready endpoints:** Liveness failures trigger pod restart. Readiness failures trigger traffic removal. A database outage should NOT trigger pod restarts (the process is healthy, the database is not). Mixing these semantics leads to restart loops during infrastructure failures.

### 5.3 Observability

**Structured logging -- why JSON:** Machine-parseable logs enable querying in Loki/Grafana. `{"level": "error", "path": "/api/posts", "duration_ms": 1523, "request_id": "abc-123"}` is queryable by path, duration, and request ID. Plain text logs require regex parsing, which is fragile and slow at scale.

**Why request ID propagation:** When a request traverses multiple services (or multiple Django views/middleware), the request ID correlates all log entries. Without it, debugging a slow request requires manually matching timestamps across log lines. With it, you filter by `request_id="abc-123"` and see the complete request lifecycle.

**Metrics -- what and why:**

| Metric | Type | Why |
|--------|------|-----|
| `django_http_requests_total` | Counter | Request rate by endpoint and status code. Detects traffic spikes and error bursts. |
| `django_http_request_duration_seconds` | Histogram | Latency distribution. p50/p95/p99 percentiles reveal tail latency that averages hide. |
| `django_db_query_duration_seconds` | Histogram | Database query performance. Correlates slow requests with slow queries. |
| `blog_posts_total` | Gauge | Business metric. Tracks content growth over time. |

**Why Prometheus over CloudWatch:** Prometheus is the standard in Kubernetes environments. It integrates natively with Grafana dashboards and Alertmanager. CloudWatch requires AWS-specific SDK calls and is more expensive at high metric volumes. Since the target stack includes Grafana and Kubernetes, Prometheus is the natural choice.

**Distributed tracing -- why OpenTelemetry:** OTEL is the CNCF standard for instrumentation. It provides vendor-neutral SDKs and auto-instrumentation for Django and psycopg. The trace data can be exported to Jaeger, Tempo, or any OTLP-compatible backend. Locking into Jaeger's SDK would make backend switching expensive.

### 5.4 CI/CD Pipeline

**Why GitHub Actions over ArgoCD for CI:** GitHub Actions runs in the same repository as the code. It has native GitHub integration (PR checks, status badges, deployment approvals). ArgoCD is a GitOps controller for Kubernetes deployments, not a CI system. The correct architecture is: GitHub Actions builds and pushes images, ArgoCD (or Helm) deploys them.

**Pipeline stages and their purpose:**

1. **Lint + Format** -- Catch style issues before they reach review. Takes <10 seconds. Blocks merging if ruff fails.
2. **Test** -- Validate correctness. Uses PostgreSQL service container for isolation. Each test run starts with a clean database.
3. **Build** -- Create Docker image, push to registry. Only runs on main branch (not every PR).
4. **Deploy (staging)** -- Auto-deploy to staging on main merge. Validates that the built image works in a real environment.
5. **Deploy (prod)** -- Manual approval gate. A human reviews staging smoke tests before promoting to production.

**Why manual approval for production:** Automated production deployments are appropriate for mature pipelines with comprehensive test coverage and monitoring. For a new project, manual approval adds a safety net that catches issues automation misses (unexpected data migrations, capacity implications, breaking changes in dependencies).

### 5.5 Migration Strategy

**What:** Run migrations as a pre-deploy Kubernetes Job before the new application code starts.

**Why separate from application startup:** If migrations fail, the old code continues serving. The failed migration is visible as a Kubernetes Job failure. If migrations run inside the application startup and fail, the pod enters a crash loop, and both old and new code are unavailable.

**Expand-contract pattern:** When a migration requires a schema change that the old code cannot tolerate (e.g., renaming a column), use two deployments: first add the new column (expand), deploy new code that uses both columns, then remove the old column (contract). This ensures zero downtime during schema evolution.

---

## 6. What Is Not Implemented (And Why)

| Area | Reason |
|------|--------|
| Authentication | Challenge explicitly excludes it. Design is documented in section 7. |
| Background tasks (Celery) | No async job exists in the current scope. View counts are handled atomically. Adding Celery adds a Redis queue, a worker process, and monitoring -- none of which solve an identified problem. |
| Elasticsearch | pg_trigram handles search at current scale. Elasticsearch is justified at 1M+ documents or when relevance tuning is required. |
| Read replicas | Single PostgreSQL handles 100k posts with proper indexes. Replicas are justified when read throughput exceeds a single node's capacity (~10k QPS for simple queries). |
| Rate limiting | Infrastructure-level concern. The ingress controller or a WAF handles rate limiting at the edge. Application-level rate limiting adds complexity without edge protection. |
| WAF | Edge security is a platform decision, not an application decision. Documented as future consideration. |

---

## 7. Authentication Design (Not Implemented)

The challenge explicitly excludes authentication implementation. This section documents the recommended architecture for future reference.

### 7.1 Token-Based Authentication

JWT (JSON Web Tokens) with access and refresh token pairs. Access tokens expire in 15 minutes. Refresh tokens expire in 7 days. Token rotation on refresh prevents token reuse attacks.

**Why JWT over session-based auth:** The API is consumed by multiple clients (web, mobile, service-to-service). JWT is stateless -- the server does not store session state. Any service can validate a token without a database lookup. Session-based auth requires a shared session store (Redis) and adds a network roundtrip to every authenticated request.

### 7.2 Authorization Model

```
Role-Based Access Control (RBAC)
├── reader: view posts, create comments
├── author: reader + create/edit/delete own posts
└── admin: author + manage users, moderate all comments
```

**Why RBAC over ABAC:** RBAC maps cleanly to the domain (readers, authors, admins). ABAC (Attribute-Based Access Control) is more flexible but adds evaluation complexity. For a blog, the access patterns are simple and well-defined. ABAC is justified when access depends on dynamic attributes (time of day, user department, resource sensitivity).

### 7.3 Service-to-Service Authentication

API keys for internal service calls. mTLS for service mesh communication if the infrastructure adopts a service mesh (Istio, Linkerd).

---

## 8. Testing Strategy

### 8.1 Test Philosophy

Tests validate behavior, not implementation. A test that passes when the implementation changes but the behavior is preserved is a good test. A test that fails when the implementation changes but the behavior is preserved is a brittle test.

### 8.2 Test Layers

| Layer | Purpose | Scope |
|-------|---------|-------|
| Unit | Validate business logic in isolation | Model methods, serialization logic, utility functions |
| Integration | Validate API contract and database interaction | All endpoints with realistic data |
| Performance | Validate response time under load | All read endpoints against seed data |

### 8.3 Test Infrastructure

- `pytest-django` with `@pytest.mark.django_db` for database access
- Factory Boy for test data generation (deterministic, fast, readable)
- `pytest-benchmark` for performance regression detection
- PostgreSQL service container in CI for test isolation

---

## 9. Implementation Order

| Phase | Task | Est. Hours | Rationale |
|-------|------|-----------|-----------|
| 1 | Environment variables + `.env.example` | 0.5 | Blocks everything -- cannot run locally without this |
| 1 | Dockerfile + docker-compose.yml | 1.0 | Enables consistent development environment |
| 1 | Pre-commit hooks | 0.5 | Prevents formatting noise in subsequent commits |
| 2 | Database indexes migration | 0.5 | Highest impact per line of code |
| 2 | Query optimization (N+1 elimination) | 1.0 | Second highest impact -- eliminates 90k queries |
| 2 | Pagination implementation | 1.0 | Required before any endpoint is usable at scale |
| 2 | Search optimization (pg_trigram) | 0.5 | Targeted fix for a specific bottleneck |
| 2 | Caching layer (Redis) | 1.0 | Reduces database load for repeated reads |
| 3 | Health check endpoints | 0.5 | Required for Kubernetes deployment |
| 3 | Structured logging | 0.5 | Required for production debugging |
| 3 | Kubernetes manifests | 1.0 | Deployment infrastructure |
| 3 | CI/CD pipeline | 1.0 | Automated quality gates and deployment |
| 3 | NOTES.md documentation | 0.5 | The primary artifact the team reviews |
| - | **Total** | **~9.5** | |

---

## 10. Tradeoff Decisions

Every decision here is a deliberate choice with acknowledged cost:

| Decision | Alternative Rejected | Cost Accepted |
|----------|---------------------|---------------|
| Offset pagination | Cursor-based pagination | Deep pages (>1000) slow down. Acceptable for 100k scale. |
| pg_trigram | Elasticsearch | No faceted search, no relevance tuning, no synonyms. Acceptable for substring matching. |
| Redis cache-aside | In-process cache | Cache invalidation across workers requires Redis. In-process would be faster but inconsistent. |
| Helm over raw manifests | Kustomize | Helm has a steeper learning curve. Kustomize is simpler but lacks templating for environment-specific values. |
| Gunicorn (WSGI) | Uvicorn (ASGI) | No async views. ASGI migration would require refactoring all views. Not justified for current load. |
| No Celery | Background task queue | View count updates are synchronous. If they become a bottleneck, Celery or a write-behind cache is the next step. |
| Manual prod deployment | Fully automated | Adds a human checkpoint. Cost: slower deployments. Benefit: catches issues automation misses. |
| `CONN_MAX_AGE` | PgBouncer | Sufficient for 4 workers. PgBouncer adds another service to operate. |
