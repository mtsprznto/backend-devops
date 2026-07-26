from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone


class User(models.Model):
    username = models.CharField(max_length=64, unique=True)
    email = models.CharField(max_length=255)
    display_name = models.CharField(max_length=128)
    bio = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    # Password stored as a hash. Never store plaintext.
    # Django's make_password uses PBKDF2 by default (SHA256, 600k iterations).
    # Why not bcrypt/argon2: PBKDF2 is sufficient for API tokens and avoids
    # the C dependency (argon2-cffi, bcrypt). For high-security contexts
    # (e.g., financial apps), switch to Argon2 via PASSWORD_HASHERS setting.
    password_hash = models.CharField(max_length=128, blank=True, default="")

    def set_password(self, raw_password: str) -> None:
        """Hash and store the password. Never store plaintext."""
        self.password_hash = make_password(raw_password)

    def check_password(self, raw_password: str) -> bool:
        """Verify a password against the stored hash.
        Returns False if no password is set (e.g., seeded users without auth).
        """
        if not self.password_hash:
            return False
        return check_password(raw_password, self.password_hash)

    def __str__(self) -> str:
        return self.username


class Tag(models.Model):
    name = models.CharField(max_length=64, unique=True)
    slug = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.name


class Post(models.Model):
    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="posts")
    title = models.CharField(max_length=255)
    body = models.TextField()
    is_published = models.BooleanField(default=True)
    view_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    tags = models.ManyToManyField(Tag, related_name="posts", blank=True)

    def __str__(self) -> str:
        return self.title


class Comment(models.Model):
    post = models.ForeignKey(Post, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(User, on_delete=models.CASCADE, related_name="comments")
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)
