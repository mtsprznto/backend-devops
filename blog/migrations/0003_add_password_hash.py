# Migration: Add password_hash field to User model.
# Why this field: Enables JWT authentication. Passwords are stored as
# PBKDF2 hashes (Django default). Seeded users get a default password
# so the API can be tested with auth without manual user creation.

from django.contrib.auth.hashers import make_password
from django.db import migrations, models


DEFAULT_SEED_PASSWORD = "testpass123"


def set_default_passwords(apps, schema_editor):
    """Set a default password for all existing users.

    Why RunPython: bulk_create() in the seed command skips save(), so
    passwords were never set. This migration backfills them so the auth
    endpoints work against the seeded data.
    """
    User = apps.get_model("blog", "User")
    password_hash = make_password(DEFAULT_SEED_PASSWORD)
    User.objects.all().update(password_hash=password_hash)


class Migration(migrations.Migration):

    dependencies = [
        ("blog", "0002_performance_indexes"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="password_hash",
            field=models.CharField(blank=True, default="", max_length=128),
        ),
        migrations.RunPython(set_default_passwords, migrations.RunPython.noop),
    ]
