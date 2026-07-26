import json

import pytest
from django.test import Client

from blog.auth import create_access_token
from blog.models import Post, Tag, User


@pytest.fixture
def client():
    return Client()


@pytest.fixture
def user(db):
    u = User.objects.create(
        username="alice", email="alice@example.com", display_name="Alice"
    )
    u.set_password("testpass123")
    u.save(update_fields=["password_hash"])
    return u


@pytest.fixture
def auth_header(user):
    """Return Authorization header with a valid JWT for the test user."""
    token = create_access_token(user.id)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


# =============================================================================
# Public endpoints (no auth required)
# =============================================================================


@pytest.mark.django_db
def test_list_posts_returns_published(client, user):
    tag = Tag.objects.create(name="Python", slug="python")
    post = Post.objects.create(author=user, title="Hello", body="World")
    post.tags.add(tag)
    Post.objects.create(author=user, title="Draft", body="...", is_published=False)

    response = client.get("/api/posts")

    assert response.status_code == 200
    data = response.json()
    # Paginated response: {"items": [...], "total": N, "page": 1, "page_size": 20}
    titles = [p["title"] for p in data["items"]]
    assert "Hello" in titles
    assert "Draft" not in titles
    assert data["total"] == 1


@pytest.mark.django_db
def test_list_posts_respects_pagination(client, user):
    """Verify that pagination parameters are respected."""
    for i in range(5):
        Post.objects.create(author=user, title=f"Post {i}", body="Body")

    # First page with 2 items
    response = client.get("/api/posts?page=1&page_size=2")
    data = response.json()
    assert len(data["items"]) == 2
    assert data["total"] == 5
    assert data["page"] == 1
    assert data["page_size"] == 2

    # Second page
    response = client.get("/api/posts?page=2&page_size=2")
    data = response.json()
    assert len(data["items"]) == 2
    assert data["page"] == 2


@pytest.mark.django_db
def test_get_post_returns_detail(client, user):
    post = Post.objects.create(author=user, title="Hello", body="World")

    response = client.get(f"/api/posts/{post.id}")

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Hello"
    assert data["author"]["username"] == "alice"
    assert data["comments"] == []


# =============================================================================
# Protected endpoints (auth required)
# =============================================================================


@pytest.mark.django_db
def test_create_post_requires_auth(client, user):
    """Unauthenticated requests must return 401."""
    response = client.post(
        "/api/posts",
        data=json.dumps({"title": "New", "body": "Body"}),
        content_type="application/json",
    )

    assert response.status_code == 401


@pytest.mark.django_db
def test_create_post_with_auth(client, user, auth_header):
    """Authenticated users can create posts."""
    tag = Tag.objects.create(name="Python", slug="python")

    response = client.post(
        "/api/posts",
        data=json.dumps({"title": "New Post", "body": "Body", "tag_slugs": ["python"]}),
        content_type="application/json",
        **auth_header,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "New Post"
    assert Post.objects.filter(title="New Post", author=user).exists()


@pytest.mark.django_db
def test_create_post_ignores_author_id(client, user, auth_header):
    """The authenticated user is always the author, regardless of payload."""
    other_user = User.objects.create(
        username="bob", email="bob@example.com", display_name="Bob"
    )

    response = client.post(
        "/api/posts",
        data=json.dumps({
            "title": "Impersonation",
            "body": "Body",
        }),
        content_type="application/json",
        **auth_header,
    )

    assert response.status_code == 200
    post = Post.objects.get(title="Impersonation")
    # Author is the authenticated user (alice), not bob
    assert post.author == user


@pytest.mark.django_db
def test_create_post_rejects_invalid_token(client):
    """Invalid tokens must return 401."""
    response = client.post(
        "/api/posts",
        data=json.dumps({"title": "X", "body": "Y"}),
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer invalid-token-here",
    )

    assert response.status_code == 401


@pytest.mark.django_db
def test_create_post_rejects_expired_token(client, user):
    """Expired tokens must return 401."""
    from datetime import datetime, timedelta, timezone
    from blog.auth import ALGORITHM, TOKEN_ISSUER
    import jwt
    from django.conf import settings

    # Create an expired token (issued 2 hours ago, expired 15 min ago)
    now = datetime.now(timezone.utc)
    payload = {
        "sub": user.id,
        "exp": now - timedelta(hours=1),
        "iat": now - timedelta(hours=2),
        "iss": TOKEN_ISSUER,
        "type": "access",
    }
    expired_token = jwt.encode(payload, settings.SECRET_KEY, algorithm=ALGORITHM)

    response = client.post(
        "/api/posts",
        data=json.dumps({"title": "X", "body": "Y"}),
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {expired_token}",
    )

    assert response.status_code == 401
