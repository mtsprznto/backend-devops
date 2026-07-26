from django.contrib import admin
from django.urls import path
from ninja import NinjaAPI

from blog.api import router as blog_router
from blog.auth_api import router as auth_router
from blog.health import router as health_router

api = NinjaAPI(
    title="Blog API",
    version="1.0.0",
    description="Content service: users, posts, comments, tags.",
)

# Health checks are mounted at the root level (no prefix) so they are
# accessible at /api/health and /api/ready. Kubernetes probes hit these
# paths directly.
api.add_router("/", health_router)

# Auth endpoints are mounted at /api/auth/login, /api/auth/register, etc.
api.add_router("/", auth_router)

# Blog endpoints are mounted under /api/posts, /api/users, etc.
api.add_router("/", blog_router)

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", api.urls),
]
