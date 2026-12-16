from django.urls import reverse
from wagtail import hooks
from wagtail.admin.menu import MenuItem
from wagtail.admin.viewsets.model import ModelViewSet
from wagtail.permission_policies import ModelPermissionPolicy
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet

from .models import BackupRun, Sponsor


class SponsorViewSet(SnippetViewSet):
    model = Sponsor
    icon = "pick"
    menu_label = "Sponsors"
    menu_name = "sponsors"
    menu_order = 200
    add_to_admin_menu = True
    list_display = ["name", "is_main", "is_visible", "sort_order"]
    list_filter = ["is_main", "is_visible"]


register_snippet(SponsorViewSet)


class BackupRunPolicy(ModelPermissionPolicy):
    """Back-ups maakt de container zelf; beheerders kijken enkel (en mogen oude regels opruimen)."""

    def user_has_permission(self, user, action):
        if action in ("add", "change"):
            return False
        return user.is_superuser and super().user_has_permission(user, action)

    def user_has_any_permission(self, user, actions):
        return any(self.user_has_permission(user, action) for action in actions)


class BackupRunViewSet(ModelViewSet):
    model = BackupRun
    icon = "download"
    menu_label = "Back-ups"
    list_display = ["started_at", "ok", "uploaded", "size_mb", "message"]
    list_filter = ["ok", "uploaded"]
    inspect_view_enabled = True
    copy_view_enabled = False
    form_fields = []

    @property
    def permission_policy(self):
        return BackupRunPolicy(self.model)


backup_viewset = BackupRunViewSet("backups")


@hooks.register("register_admin_viewset")
def register_backup_viewset():
    return backup_viewset


class SuperuserSettingsItem(MenuItem):
    def is_shown(self, request):
        return request.user.is_superuser


@hooks.register("register_settings_menu_item")
def backup_menu_item():
    return SuperuserSettingsItem("Back-ups", reverse("backups:index"), icon_name="download", order=900)
