import json

import pytest
from django.test import Client

from blog.auth import create_access_token, create_refresh_token
from blog.models import User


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


# =============================================================================
# Login
# =============================================================================


@pytest.mark.django_db
def test_login_success(client, user):
    response = client.post(
        "/api/auth/login",
        data=json.dumps({"username": "alice", "password": "testpass123"}),
        content_type="application/json",
    )

    assert response.status_code == 200
    data = response.json()
    assert "access" in data
    assert "refresh" in data
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 900


@pytest.mark.django_db
def test_login_wrong_password(client, user):
    response = client.post(
        "/api/auth/login",
        data=json.dumps({"username": "alice", "password": "wrongpass"}),
        content_type="application/json",
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid credentials"


@pytest.mark.django_db
def test_login_nonexistent_user(client):
    response = client.post(
        "/api/auth/login",
        data=json.dumps({"username": "nobody", "password": "testpass123"}),
        content_type="application/json",
    )

    assert response.status_code == 401
    # Same error message as wrong password (prevents user enumeration)
    assert response.json()["detail"] == "Invalid credentials"


# =============================================================================
# Register
# =============================================================================


@pytest.mark.django_db
def test_register_success(client):
    response = client.post(
        "/api/auth/register",
        data=json.dumps({
            "username": "newuser",
            "email": "new@example.com",
            "display_name": "New User",
            "password": "securepass123",
        }),
        content_type="application/json",
    )

    assert response.status_code == 200
    data = response.json()
    assert "access" in data
    assert "refresh" in data
    assert User.objects.filter(username="newuser").exists()


@pytest.mark.django_db
def test_register_short_password(client):
    response = client.post(
        "/api/auth/register",
        data=json.dumps({
            "username": "newuser",
            "email": "new@example.com",
            "display_name": "New",
            "password": "short",
        }),
        content_type="application/json",
    )

    assert response.status_code == 422


@pytest.mark.django_db
def test_register_duplicate_username(client, user):
    response = client.post(
        "/api/auth/register",
        data=json.dumps({
            "username": "alice",
            "email": "other@example.com",
            "display_name": "Other",
            "password": "securepass123",
        }),
        content_type="application/json",
    )

    assert response.status_code == 422


# =============================================================================
# Refresh token
# =============================================================================


@pytest.mark.django_db
def test_refresh_success(client, user):
    refresh = create_refresh_token(user.id)

    response = client.post(
        "/api/auth/refresh",
        data=json.dumps({"refresh": refresh}),
        content_type="application/json",
    )

    assert response.status_code == 200
    data = response.json()
    assert "access" in data
    assert "refresh" in data


@pytest.mark.django_db
def test_refresh_invalid_token(client):
    response = client.post(
        "/api/auth/refresh",
        data=json.dumps({"refresh": "invalid-token"}),
        content_type="application/json",
    )

    assert response.status_code == 401


@pytest.mark.django_db
def test_refresh_rejects_access_token(client, user):
    """An access token cannot be used as a refresh token."""
    access = create_access_token(user.id)

    response = client.post(
        "/api/auth/refresh",
        data=json.dumps({"refresh": access}),
        content_type="application/json",
    )

    assert response.status_code == 401


# =============================================================================
# Me endpoint
# =============================================================================


@pytest.mark.django_db
def test_me_success(client, user):
    token = create_access_token(user.id)

    response = client.get(
        "/api/auth/me",
        HTTP_AUTHORIZATION=f"Bearer {token}",
    )

    assert response.status_code == 200
    data = response.json()
    assert data["username"] == "alice"
    assert data["email"] == "alice@example.com"


@pytest.mark.django_db
def test_me_requires_auth(client):
    response = client.get("/api/auth/me")

    assert response.status_code == 401
