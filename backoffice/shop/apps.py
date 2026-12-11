from django.apps import AppConfig
from django.contrib.admin import apps as admin_apps


class MarionAdminConfig(admin_apps.AdminConfig):
    default = False
    default_site = "shop.site.MarionAdminSite"


class ShopConfig(AppConfig):
    default = True
    name = "shop"
    verbose_name = "Shop"
    default_auto_field = "django.db.models.BigAutoField"
