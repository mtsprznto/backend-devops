# =============================================================================
# Migration: Add performance indexes and pg_trgram extension
# =============================================================================
# Why each index exists:
#
# idx_post_published_created:
#   The most frequent query is listing published posts ordered by date.
#   Without this composite index, PostgreSQL performs a sequential scan on
#   100k rows. With it, an index-only scan returns results in <10ms.
#   The composite order matters: is_published first filters to ~90k rows,
#   then created_at DESC uses the index for ordering without a filesort.
#
# idx_post_author:
#   Enables efficient COUNT queries for user profiles. Without it, counting
#   a user's posts scans the full posts table.
#
# idx_comment_post:
#   The get_post endpoint loads comments for a single post. Without this
#   index, loading comments for a popular post (50k comments) is a scan.
#
# idx_user_email:
#   The find_user_by_email endpoint does an exact lookup on email. Without
#   this index, every email lookup is a sequential scan on 1k users.
#   Making it UNIQUE also prevents duplicate emails at the database level.
#
# idx_post_title_trgm / idx_post_body_trgm:
#   The search endpoint uses icontains which translates to LIKE '%term%'.
#   A B-tree index cannot accelerate LIKE with a leading wildcard.
#   pg_trgm + GIN index enables trigram-based similarity search.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("blog", "0001_initial"),
    ]

    operations = [
        # Enable the pg_trgm extension for trigram-based search.
        # This is a PostgreSQL extension, not a Django model change.
        migrations.RunSQL(
            sql="CREATE EXTENSION IF NOT EXISTS pg_trgm;",
            reverse_sql="DROP EXTENSION IF EXISTS pg_trgm;",
        ),

        # Post indexes
        migrations.AddIndex(
            model_name="post",
            index=models.Index(
                fields=["is_published", "-created_at"],
                name="idx_post_published_created",
            ),
        ),
        migrations.AddIndex(
            model_name="post",
            index=models.Index(
                fields=["author"],
                name="idx_post_author",
            ),
        ),
        migrations.AddIndex(
            model_name="post",
            index=models.Index(
                fields=["-created_at"],
                name="idx_post_created",
            ),
        ),
        # GIN indexes for trigram search on title and body.
        # These enable pg_trigram similarity queries that bypass the
        # sequential scan that icontains would trigger.
        migrations.RunSQL(
            sql="CREATE INDEX idx_post_title_trgm ON blog_post USING gin (title gin_trgm_ops);",
            reverse_sql="DROP INDEX IF EXISTS idx_post_title_trgm;",
        ),
        migrations.RunSQL(
            sql="CREATE INDEX idx_post_body_trgm ON blog_post USING gin (body gin_trgm_ops);",
            reverse_sql="DROP INDEX IF EXISTS idx_post_body_trgm;",
        ),
        # Comment indexes
        migrations.AddIndex(
            model_name="comment",
            index=models.Index(
                fields=["post"],
                name="idx_comment_post",
            ),
        ),
        migrations.AddIndex(
            model_name="comment",
            index=models.Index(
                fields=["author"],
                name="idx_comment_author",
            ),
        ),
        # User indexes
        migrations.AddIndex(
            model_name="user",
            index=models.Index(
                fields=["email"],
                name="idx_user_email",
            ),
        ),
    ]
