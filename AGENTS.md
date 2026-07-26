# AGENTS.md

## Purpose

This file defines the rules and principles that govern how code is written, documented, and reviewed in this project. Every contribution -- human or AI -- must follow these guidelines. They are not suggestions.

---

## Codebase Knowledge Graph

This project is indexed in `codebase-memory-mcp` under the project name `backend-devops`. Before writing any code, every agent MUST query the knowledge graph to understand what exists.

### Mandatory Pre-Flight Check

Before modifying any file or adding new code:

1. `search_graph(project="backend-devops", query="<what you are looking for>")` -- Find existing functions, classes, or routes related to your change.
2. `get_architecture(project="backend-devops")` -- Understand the current structure and boundaries.
3. `trace_path(function_name="<function>", project="backend-devops")` -- Understand who calls what and what depends on your change.
4. `get_code_snippet(qualified_name="<exact name>", project="backend-devops")` -- Read the actual source before modifying it.

### Why This Matters

The knowledge graph captures relationships that grep cannot: call chains, dependency direction, data flow, and architectural boundaries. Querying it before coding prevents:
- Duplicating existing functionality
- Breaking call chains you did not know existed
- Violating architectural boundaries between layers
- Introducing patterns that conflict with existing code

### Graph Schema

- **Nodes:** Function, Method, Class, Interface, File, Folder, Module, Route, Variable, Section, Decorator, Branch, Project
- **Edges:** CALLS, IMPORTS, DEFINES, DEFINES_METHOD, HANDLES, DECORATES, USAGE, WRITES, CONTAINS_FILE, CONTAINS_FOLDER, TESTS, SEMANTICALLY_RELATED, HAS_BRANCH

### Example Queries

```
# Find all API endpoints
search_graph(project="backend-devops", query="api endpoint handler")

# Find all database queries
search_graph(project="backend-devops", query="objects filter get")

# Find serialization functions
search_graph(project="backend-devops", query="serialize")

# Trace what calls a function
trace_path(function_name="list_posts", project="backend-devops", direction="inbound")

# Get the full source of a function
get_code_snippet(qualified_name="backend-devops.blog.api.list_posts", project="backend-devops")
```

---

## Core Principles

### 1. Every Decision Requires a Justification

No pattern, library, or architecture choice is applied because "it is best practice." Every technical decision must answer three questions:

- What problem does this solve?
- What alternatives were considered and why were they rejected?
- What cost or trade-off does this choice accept?

If you cannot answer these three questions, the decision is not ready to implement.

### 2. Document the Why, Not Just the What

Code comments and documentation explain reasoning, not syntax. A comment that says "add index for performance" is useless. A comment that says "this composite index exists because list_posts filters by is_published and orders by created_at DESC; without it, PostgreSQL performs a sequential scan on 100k rows" is useful.

### 3. Solve the Identified Problem, Not the Hypothetical Problem

Do not add infrastructure that solves no current problem. If there are no background jobs, do not add Celery. If there are no complex search requirements, do not add Elasticsearch. Every addition must be justified by an identified bottleneck or requirement.

The test is: "If I remove this component, what specific problem recurs?" If the answer is vague or hypothetical, the component should not exist.

### 4. Prefer Simplicity Over Cleverness

A simple solution that the team can understand, debug, and modify is always preferred over a clever solution that is faster but opaque. Readability is a feature. Code that requires a paragraph of explanation to understand is a design smell.

### 5. Make the Implicit Explicit

Assumptions, constraints, trade-offs, and limitations must be written down. If a decision is based on an assumption ("we assume 100k posts is the realistic upper bound"), state the assumption. When the assumption proves wrong, the decision can be revisited with context.

---

## Code Standards

### Python

- Follow PEP 8. Use ruff for linting and formatting.
- Type hints on all public functions. Internal helpers may omit them.
- Docstrings on classes and public functions. One line for simple functions, multi-line for complex logic.
- No `*` imports. Explicit imports only.
- Maximum line length: 100 characters (as configured in pyproject.toml).

### Django

- Models define data and behavior. Business logic does not belong in views or serializers.
- Queries use `select_related` and `prefetch_related` to avoid N+1. Every query hitting a loop must be examined for this pattern.
- Migrations are backward-compatible. Use the expand-contract pattern for breaking schema changes.
- Settings are read from environment variables. No hardcoded secrets.

### API Design

- All list endpoints use pagination. No unbounded result sets.
- Error responses use consistent structure. 4xx for client errors, 5xx for server errors.
- Input validation happens at the schema layer (Pydantic/django-ninja).
- Output serialization uses defined schemas, not ad-hoc dictionaries.

### Testing

- Tests validate behavior, not implementation details.
- Every test has a clear name describing the scenario: `test_list_posts_returns_only_published` is good, `test_posts` is bad.
- Test data uses Factory Boy. No hand-crafted fixture data.
- Performance tests benchmark against the seeded dataset (100k posts, 500k comments).

### Documentation

- `NOTES.md` is the primary documentation artifact. It explains what was done, what was skipped, and why.
- `docs/SPEC.md` is the technical specification. Every decision is justified.
- Code comments explain non-obvious logic. Obvious code needs no comment.
- No emojis in code, comments, commit messages, or documentation.

---

## Architecture Rules

### Databases

- Indexes exist because a specific query pattern requires them. No speculative indexing.
- Connection pooling is configured before deployment. No connection-per-request patterns.
- Migrations run before application code deploys. Never in parallel with traffic.

### Caching

- Cache-aside is the default pattern. Write-through only when consistency is critical.
- Every cached endpoint defines TTL and invalidation strategy.
- Search queries are not cached. User-specific queries produce unique keys with low hit rates.

### Containers

- Multi-stage builds. Build dependencies are not in the runtime image.
- Non-root user in all containers.
- Health checks on all services. Liveness does not check external dependencies.

### Kubernetes

- Minimum 2 replicas. No single point of failure.
- Liveness and readiness probes are separate endpoints with different semantics.
- Resource limits are set on all pods. No unlimited CPU or memory.
- PDB ensures at least 1 pod survives voluntary disruptions.

### CI/CD

- Linting and formatting run on every commit.
- Tests run against a real database, not SQLite.
- Docker builds use layer caching.
- Production deployments require manual approval until the pipeline is proven reliable.

---

## Forbidden Patterns

1. **Hardcoded secrets.** Credentials in source code, regardless of environment.
2. **Unbounded queries.** Any queryset returned to a client must be paginated.
3. **N+1 queries in loops.** Every loop over querysets must use `select_related` or `prefetch_related`.
4. **`ALLOWED_HOSTS = ["*"]`** in any non-development setting.
5. **Read-modify-write without atomicity.** Use `F()` expressions for counter updates.
6. **Silent error swallowing.** Exceptions are logged, not hidden.
7. **Magic numbers.** Thresholds, limits, and timeouts are named constants or environment variables.
8. **Premature optimization.** Add caching, indexing, or compression only when a bottleneck is measured, not when it is imagined.

---

## Review Checklist

Before submitting any change, verify:

- [ ] Every technical decision has a written justification (code comment, SPEC, or NOTES)
- [ ] No unbounded queries reach the API layer
- [ ] No N+1 queries exist in hot paths
- [ ] Database indexes exist for all filtered/ordered query patterns
- [ ] Environment variables are used for all configuration
- [ ] Health checks reflect actual service state
- [ ] Error responses are structured and informative
- [ ] Tests validate the new behavior
- [ ] Documentation reflects the change
