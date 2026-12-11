"""The Marion admin site: branded, with a "needs attention" panel on the home page."""
from __future__ import annotations

from django.conf import settings
from django.contrib import admin


def staff_branch(user):
    """The branch a staff member is limited to, or None for all branches."""
    if user.is_superuser:
        return None
    profile = getattr(user, "marion_profile", None)
    return profile.branch if profile and profile.branch_id else None


class MarionAdminSite(admin.AdminSite):
    site_header = "Marion back office"
    site_title = "Marion back office"
    index_title = "Today"
    index_template = "admin/marion_index.html"
    enable_nav_sidebar = False

    def each_context(self, request):
        ctx = super().each_context(request)
        ctx["storefront_url"] = settings.STOREFRONT_URL
        ctx["staff_branch"] = staff_branch(request.user) if request.user.is_authenticated else None
        return ctx

    def index(self, request, extra_context=None):
        from .services import attention_counts

        branch = staff_branch(request.user)
        try:
            counts = attention_counts(branch.id if branch else None)
        except Exception:                                   # the panel is a convenience; never block the admin
            counts = None
        return super().index(request, {**(extra_context or {}), "counts": counts, "branch": branch})
