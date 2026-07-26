import json

import pytest
from django.test import Client

from blog.auth import create_access_token
from blog.models import Comment, Post, User


@pytest.fixture
def client():
    return Client()


@pytest.fixture
def user(db):
    u = User.objects.create(
        username="bob", email="bob@example.com", display_name="Bob"
    )
    u.set_password("testpass123")
    u.save(update_fields=["password_hash"])
    return u


@pytest.fixture
def auth_header(user):
    """Return Authorization header with a valid JWT for the test user."""
    token = create_access_token(user.id)
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


@pytest.mark.django_db
def test_create_comment_requires_auth(client):
    """Unauthenticated requests must return 401."""
    user = User.objects.create(
        username="bob", email="bob@example.com", display_name="Bob"
    )
    post = Post.objects.create(author=user, title="T", body="B")

    response = client.post(
        f"/api/posts/{post.id}/comments",
        data=json.dumps({"body": "Nice post!"}),
        content_type="application/json",
    )

    assert response.status_code == 401
    # HttpBearer returns "Unauthorized" by default when no token is provided


@pytest.mark.django_db
def test_create_comment_with_auth(client, user, auth_header):
    """Authenticated users can create comments."""
    post = Post.objects.create(author=user, title="T", body="B")

    response = client.post(
        f"/api/posts/{post.id}/comments",
        data=json.dumps({"body": "Nice post!"}),
        content_type="application/json",
        **auth_header,
    )

    assert response.status_code == 200
    assert Comment.objects.filter(post=post, body="Nice post!").exists()


@pytest.mark.django_db
def test_create_comment_rejects_invalid_token(client):
    """Invalid tokens must return 401."""
    user = User.objects.create(
        username="bob", email="bob@example.com", display_name="Bob"
    )
    post = Post.objects.create(author=user, title="T", body="B")

    response = client.post(
        f"/api/posts/{post.id}/comments",
        data=json.dumps({"body": "Nice post!"}),
        content_type="application/json",
        HTTP_AUTHORIZATION="Bearer invalid-token-here",
    )

    assert response.status_code == 401
