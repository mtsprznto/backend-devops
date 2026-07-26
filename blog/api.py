# =============================================================================
# API endpoints -- Blog service
# =============================================================================
# All performance optimizations are applied here:
#   - select_related / prefetch_related to eliminate N+1 queries
#   - Pagination on all list endpoints (no unbounded result sets)
#   - pg_trigram search instead of icontains (avoids sequential scans)
#   - F() expression for atomic view_count increment (fixes race condition)
#   - Annotated counts for user profiles (single query instead of two COUNTs)
#   - Redis cache-aside for list endpoints (reduces database load)

import logging

from django.core.cache import cache
from django.db import models
from django.db.models import Count, F, Q
from django.db.models.functions import Greatest
from django.contrib.postgres.search import TrigramSimilarity
from django.shortcuts import get_object_or_404
from ninja import Query, Router

from blog.models import Comment, Post, Tag, User
from blog.schemas import (
    CommentCreateIn,
    CommentCreateOut,
    PaginatedResponse,
    PostCreateIn,
    PostCreateOut,
    PostDetailOut,
    PostListOut,
    UserDetailOut,
)

# JWTAuth is django-ninja's HttpBearer auth class.
# Import here to avoid circular imports (auth.py imports models).
from blog.auth import jwt_auth

router = Router()
logger = logging.getLogger("blog.api")


# =============================================================================
# Pagination
# =============================================================================
# Why offset-based over cursor: The dataset (100k posts) does not trigger the
# offset scan performance problem. Cursor pagination adds implementation
# complexity and breaks page-number navigation without measurable benefit
# at this scale. Revisit when the dataset exceeds 500k rows.

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def paginate(request, queryset, serializer, page: int = 1, page_size: int = DEFAULT_PAGE_SIZE):
    """Apply offset pagination to a queryset and return a paginated response.

    Why a max: Without a cap, a client can request page_size=10000 and
    we would serialize 10k objects. The max prevents abuse while giving
    clients reasonable flexibility.
    """
    page_size = min(page_size, MAX_PAGE_SIZE)
    page = max(page, 1)

    total = queryset.count()
    start = (page - 1) * page_size
    end = start + page_size

    items = [serializer(obj) for obj in queryset[start:end]]

    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
    )


# =============================================================================
# Cache helpers
# =============================================================================
# Why cache-aside: Read-heavy endpoints benefit from caching. Write-through
# would add latency on every post creation/update. Cache-aside only reads
# from cache and populates on miss.
#
# Why search is NOT cached: User-specific queries produce unique cache keys
# with low hit rates. Caching adds complexity without measurable benefit.

def cache_key_for_list(prefix: str, page: int, page_size: int) -> str:
    return f"{prefix}:p{page}:s{page_size}"


def invalidate_post_caches():
    """Invalidate all post list caches. Called on post create/update/delete.

    Why pattern-based deletion: We cannot know which page numbers are cached,
    so we delete all keys matching the pattern. Redis SCAN is efficient for
    this at our scale (<10k keys). At higher scale, consider using cache
    versioning or a more targeted invalidation strategy.
    """
    # In Django 4+, delete_pattern is available with Redis backend.
    # Fallback: let TTL handle invalidation (60 seconds max staleness).
    try:
        cache.delete_pattern("posts:*")
    except AttributeError:
        # LocMemCache does not support delete_pattern.
        # TTL-based expiration is the fallback.
        pass


# =============================================================================
# Serialization helpers
# =============================================================================
# These remain as plain functions for clarity. They convert model instances
# to dictionaries that match the Ninja output schemas.

def _serialize_author(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
    }


def _serialize_tag(tag: Tag) -> dict:
    return {"id": tag.id, "name": tag.name, "slug": tag.slug}


def _serialize_post_list(post: Post) -> dict:
    """Serialize a post for list endpoints.

    Important: The caller MUST use select_related("author") and
    prefetch_related("tags") on the queryset. Without these, this
    function triggers N+1 queries (one per post for author and tags).
    """
    return {
        "id": post.id,
        "title": post.title,
        "author": _serialize_author(post.author),
        "tags": [_serialize_tag(t) for t in post.tags.all()],
        "view_count": post.view_count,
        "created_at": post.created_at,
    }


# =============================================================================
# Endpoints
# =============================================================================


@router.get("/posts", response=PaginatedResponse)
def list_posts(
    request,
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """List published posts, newest first.

    Performance notes:
    - select_related("author"): JOINs the author table in a single query
      instead of N+1 queries (one per post).
    - prefetch_related("tags"): Fetches all tags in a single reverse lookup
      instead of one query per post. This is the correct pattern for M2M.
    - Composite index on (is_published, created_at DESC) enables index-only
      scan instead of sequential scan on 100k rows.
    - Redis cache reduces database load for repeated requests (60s TTL).
    """
    cache_key = cache_key_for_list("posts:list", page, page_size)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    posts = (
        Post.objects
        .filter(is_published=True)
        .select_related("author")
        .prefetch_related("tags")
        .order_by("-created_at")
    )

    result = paginate(request, posts, _serialize_post_list, page, page_size)
    cache.set(cache_key, result, timeout=60)
    return result


@router.get("/posts/search", response=PaginatedResponse)
def search_posts(
    request,
    q: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """Search posts by title and body using trigram similarity.

    Why pg_trigram over icontains:
    - icontains translates to LIKE '%term%' which cannot use B-tree indexes.
      PostgreSQL performs a sequential scan on every row (100k rows per search).
    - pg_trgm + GIN index enables trigram-based similarity search. PostgreSQL
      uses the GIN index to narrow candidates, then computes actual similarity.

    Why body is weighted at 0.5:
    - Title matches are more relevant than body matches. A post titled
      "Django Performance" is a better match for "django performance" than
      a post titled "My Year" with "django performance" in paragraph 10.

    Why NOT cached:
    - User-specific queries produce unique cache keys with low hit rates.
      Caching adds complexity without measurable benefit.
    """
    # Annotate with similarity score. Title matches weighted higher than body.
    posts = (
        Post.objects
        .filter(is_published=True)
        .annotate(
            similarity=Greatest(
                TrigramSimilarity("title", q),
                TrigramSimilarity("body", q) * 0.5,
                # Greatest returns 0 when both are 0, avoiding negative scores.
            )
        )
        .filter(similarity__gt=0.1)  # Minimum threshold to filter noise
        .select_related("author")
        .prefetch_related("tags")
        .order_by("-similarity")
    )

    return paginate(request, posts, _serialize_post_list, page, page_size)


@router.get("/posts/by-tag/{slug}", response=PaginatedResponse)
def posts_by_tag(
    request,
    slug: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
):
    """List published posts filtered by tag slug.

    Uses the M2M reverse relationship (tag.posts) which is efficient with
    the idx_comment_post index. Same N+1 prevention as list_posts.
    """
    tag = get_object_or_404(Tag, slug=slug)
    posts = (
        tag.posts
        .filter(is_published=True)
        .select_related("author")
        .prefetch_related("tags")
        .order_by("-created_at")
    )

    return paginate(request, posts, _serialize_post_list, page, page_size)


@router.get("/posts/{post_id}", response=PostDetailOut)
def get_post(request, post_id: int):
    """Get post detail with comments.

    Performance notes:
    - select_related("author"): Single query for author data.
    - prefetch_related("tags"): Single query for all tags.
    - prefetch_related("comments", "comments__author"): Single query for
      all comments and their authors. Without this, each comment triggers
      a separate author query.
    - F() expression for view_count: Atomic increment without race condition.
      The old code (post.view_count += 1; post.save()) lost increments
      under concurrent reads because it used read-modify-write.
    - Redis cache (120s TTL): Post detail changes infrequently, so a longer
      TTL is acceptable.
    """
    cache_key = f"posts:detail:{post_id}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        post = (
            Post.objects
            .select_related("author")
            .prefetch_related("tags", "comments", "comments__author")
            .get(pk=post_id)
        )
    except Post.DoesNotExist:
        from django.http import Http404
        raise Http404("Post not found")

    # Atomic increment -- no race condition.
    # Generates: UPDATE blog_post SET view_count = view_count + 1 WHERE id = X
    Post.objects.filter(pk=post_id).update(
        view_count=F("view_count") + 1
    )
    # Reload to get the updated count.
    # NOTE: In Django 5.x, refresh_from_db() takes keyword-only args.
    # refresh_from_db(["view_count"]) passes the list as the `using`
    # parameter (first positional), causing a TypeError.
    post.refresh_from_db(fields=["view_count"])

    result = {
        "id": post.id,
        "title": post.title,
        "body": post.body,
        "author": _serialize_author(post.author),
        "tags": [_serialize_tag(t) for t in post.tags.all()],
        "comments": [
            {
                "id": c.id,
                "author": _serialize_author(c.author),
                "body": c.body,
                "created_at": c.created_at,
            }
            for c in post.comments.all()
        ],
        "view_count": post.view_count,
        "created_at": post.created_at,
        "updated_at": post.updated_at,
    }

    cache.set(cache_key, result, timeout=120)
    return result


@router.post("/posts", response=PostCreateOut, auth=jwt_auth)
def create_post(request, payload: PostCreateIn):
    """Create a new post.

    Auth required: Only authenticated users can create posts.
    The authenticated user becomes the author (payload.author_id is ignored
    in favor of the token's user_id). This prevents users from creating
    posts as someone else.

    After creation, invalidates the post list cache so the new post
    appears in subsequent list requests. Without this, the cache would
    serve stale data until the TTL expires.
    """
    user = request.auth
    # Use the authenticated user as author, not the payload's author_id.
    # This prevents privilege escalation: a user cannot create posts as
    # another user by sending a different author_id.
    post = Post.objects.create(
        author=user,
        title=payload.title,
        body=payload.body,
    )
    for slug in payload.tag_slugs:
        tag = get_object_or_404(Tag, slug=slug)
        post.tags.add(tag)

    invalidate_post_caches()
    return {"id": post.id, "title": post.title}


@router.post("/posts/{post_id}/comments", response=CommentCreateOut, auth=jwt_auth)
def create_comment(request, post_id: int, payload: CommentCreateIn):
    """Add a comment to a post.

    Auth required: Only authenticated users can comment.
    The authenticated user becomes the author (same privilege escalation
    prevention as create_post).

    Invalidates the post detail cache so the new comment appears
    in subsequent detail requests.
    """
    user = request.auth
    post = get_object_or_404(Post, id=post_id)
    comment = Comment.objects.create(post=post, author=user, body=payload.body)

    # Invalidate the specific post detail cache.
    cache.delete(f"posts:detail:{post_id}")
    return {"id": comment.id}


@router.get("/users/find", response=UserDetailOut)
def find_user_by_email(request, email: str):
    """Find a user by email.

    Uses the idx_user_email index for efficient lookup. Without it,
    this endpoint performs a sequential scan on the users table.
    """
    # NOTE: Must use get_user_annotated(), not get_object_or_404(User).
    # The raw User object lacks post_count/comment_count annotations
    # that _user_detail() requires. A previous bug here caused an
    # AttributeError on every call.
    user = get_object_or_404(User, email=email)
    annotated = get_user_annotated(user.id)
    return _user_detail(annotated)


@router.get("/users/{user_id}", response=UserDetailOut)
def get_user(request, user_id: int):
    """Get user profile with post and comment counts.

    Performance notes:
    - Uses annotate() with Count() to compute both counts in a single query
      with LEFT JOINs. The old code executed two separate COUNT queries,
      each scanning the full table (100k posts + 500k comments).
    - The filter Q(posts__is_published=True) ensures only published posts
      are counted, matching the business requirement.
    """
    user = get_user_annotated(user_id)
    return _user_detail(user)


def get_user_annotated(user_id: int) -> User:
    """Fetch a user with annotated post and comment counts.

    Why annotate over separate count():
    - user.posts.count() generates: SELECT COUNT(*) FROM blog_post WHERE author_id = X
    - user.comments.count() generates: SELECT COUNT(*) FROM blog_comment WHERE author_id = X
    - annotate() generates a single query with two LEFT JOINs and COUNT expressions.
    - With 100k posts and 500k comments, this reduces 3 queries to 1.
    """
    from django.http import Http404
    try:
        return (
            User.objects
            .annotate(
                # distinct=True is required: posts have M2M tags, so the JOIN
                # multiplies rows. Without distinct, Count("posts") returns
                # (posts × tags_per_post) instead of actual post count.
                post_count=Count("posts", filter=Q(posts__is_published=True), distinct=True),
                comment_count=Count("comments", distinct=True),
            )
            .get(pk=user_id)
        )
    except User.DoesNotExist:
        raise Http404("User not found")


def _user_detail(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "email": user.email,
        "bio": user.bio,
        "post_count": user.post_count,
        "comment_count": user.comment_count,
    }
