# =============================================================================
# API Schemas -- Pydantic models for request/response validation
# =============================================================================
# Why separate input/output schemas: Input schemas validate what the client
# sends. Output schemas define what the client receives. They differ in
# direction and often in shape (e.g., output includes id, created_at).
# Mixing them creates confusion about what is required vs. what is returned.

from datetime import datetime
from typing import Any

from ninja import Schema


# =============================================================================
# Output schemas (what the API returns)
# =============================================================================


class AuthorOut(Schema):
    id: int
    username: str
    display_name: str


class TagOut(Schema):
    id: int
    name: str
    slug: str


class PostListOut(Schema):
    id: int
    title: str
    author: AuthorOut
    tags: list[TagOut]
    view_count: int
    created_at: datetime


class CommentOut(Schema):
    id: int
    author: AuthorOut
    body: str
    created_at: datetime


class PostDetailOut(Schema):
    id: int
    title: str
    body: str
    author: AuthorOut
    tags: list[TagOut]
    comments: list[CommentOut]
    view_count: int
    created_at: datetime
    updated_at: datetime


class UserDetailOut(Schema):
    id: int
    username: str
    display_name: str
    email: str
    bio: str
    post_count: int
    comment_count: int


# =============================================================================
# Pagination
# =============================================================================
# Why this format: The `items` + `meta` structure is the standard for
# paginated responses. It separates the data from the pagination metadata,
# making it easy for clients to render pagination controls.
#
# Why total_pages is computed server-side: The client needs to know when
# it has reached the end. Without total, the client cannot determine this
# without making an extra request.

class PaginatedResponse(Schema):
    items: list[Any]
    total: int
    page: int
    page_size: int

    @property
    def total_pages(self) -> int:
        """Compute total pages from total and page_size."""
        import math
        return math.ceil(self.total / self.page_size) if self.page_size > 0 else 0


# =============================================================================
# Input schemas (what the API accepts)
# =============================================================================


class PostCreateIn(Schema):
    author_id: int
    title: str
    body: str
    tag_slugs: list[str] = []


class PostCreateOut(Schema):
    id: int
    title: str


class CommentCreateIn(Schema):
    author_id: int
    body: str


class CommentCreateOut(Schema):
    id: int
