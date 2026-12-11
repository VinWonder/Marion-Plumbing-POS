"""Back-office screens: products, stock, orders, customers, plumber requests, branches and staff."""
from __future__ import annotations

import importlib.util
import json
import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from django import forms
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.admin import helpers
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q, Sum
from django.http import HttpResponseRedirect
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join
from django.utils.http import urlencode

from . import services
from .models import (Branch, Brand, Category, Customer, CustomerCredential, InventoryMovement, MovementReason, Order,
                     OrderStatus, Payment, Product, ProductReview, QuoteRequest, StaffProfile, StockAlert, StockLevel,
                     SubCounty, FlashSale)
from .site import staff_branch

PRODUCT_IMG_DIR = Path(settings.PROJECT_ROOT) / "frontend" / "img" / "products"
SKU_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,39}$")


def kes(value) -> str:
    return f"KES {Decimal(value or 0):,.0f}"


# ----------------------------------------------------------------------------- product photos
def _manifest() -> dict:
    path = PRODUCT_IMG_DIR / "manifest.json"
    try:
        return _read_manifest(str(path), path.stat().st_mtime)
    except OSError:
        return {}


@lru_cache(maxsize=4)
def _read_manifest(path: str, _mtime: float) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def photo_html(sku: str, size: int = 44):
    entry = _manifest().get(sku)
    if not entry:
        return format_html('<span class="mb-nophoto" style="width:{0}px;height:{0}px">—</span>', size)
    src = entry["src"] if isinstance(entry, dict) else entry
    title = "Stock photo for illustration" if isinstance(entry, dict) and entry.get("illustrative") else ""
    return format_html('<img class="mb-thumb" src="{}{}" width="{}" height="{}" alt="" title="{}" loading="lazy">',
                       settings.STOREFRONT_URL, src, size, size, title)


def save_product_photo(sku: str, upload) -> None:
    """Store the upload as <SKU>.<ext> and rebuild the storefront's photo manifest."""
    ext = Path(upload.name).suffix.lower()
    if ext == ".jpeg":
        ext = ".jpg"
    for old in (PRODUCT_IMG_DIR / "originals").glob(f"{sku}.*"):
        old.unlink()                                    # a new upload replaces the previous photo
    with open(PRODUCT_IMG_DIR / f"{sku}{ext}", "wb") as fh:
        for chunk in upload.chunks():
            fh.write(chunk)
    spec = importlib.util.spec_from_file_location("product_images", Path(settings.PROJECT_ROOT) / "scripts" / "product_images.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build()


# ----------------------------------------------------------------------------- shared helpers
class BranchScopedMixin:
    """Staff assigned to a branch only see that branch's rows."""
    branch_field = "branch"

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        branch = staff_branch(request.user)
        return qs.filter(**{self.branch_field: branch}) if branch else qs


class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


STATUS_TONE = {"paid": "ok", "processing": "ok", "dispatched": "ok", "delivered": "done",
               "awaiting_payment": "wait", "pending": "wait", "held_for_review": "warn",
               "cancelled": "bad", "refunded": "bad"}


def badge(text: str, tone: str):
    return format_html('<span class="mb-badge {}">{}</span>', tone, text)


# ----------------------------------------------------------------------------- catalogue
@admin.register(Brand)
class BrandAdmin(admin.ModelAdmin):
    list_display = ["name", "products"]
    search_fields = ["name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("product"))

    @admin.display(ordering="n", description="products")
    def products(self, obj):
        return obj.n

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name", "parent", "slug", "products"]
    list_filter = [("parent", admin.RelatedOnlyFieldListFilter)]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ["name"]}

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("parent").annotate(n=Count("product"))

    @admin.display(ordering="n", description="products")
    def products(self, obj):
        return obj.n

    def has_delete_permission(self, request, obj=None):
        return False


class ProductForm(forms.ModelForm):
    photo = forms.ImageField(required=False, help_text="JPG, PNG or WebP. Centred on white and resized for the shop.")

    class Meta:
        model = Product
        fields = "__all__"
        widgets = {"name": forms.TextInput(attrs={"size": 60}), "description": forms.Textarea(attrs={"rows": 4})}

    def clean_sku(self):
        sku = self.cleaned_data["sku"].strip().upper()
        if not SKU_RE.match(sku):
            raise ValidationError("Use capitals, digits and dashes only, e.g. VAL-SC12")
        return sku

    def clean_photo(self):
        photo = self.cleaned_data.get("photo")
        if photo and Path(photo.name).suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
            raise ValidationError("Upload a JPG, PNG or WebP image")
        return photo

    def clean(self):
        data = super().clean()
        price, cost = data.get("base_price_kes"), data.get("cost_price_kes")
        if price is not None and cost is not None and price < cost:
            self.add_error("base_price_kes", f"Price can't be below cost ({kes(cost)}).")
        for name in ("base_price_kes", "cost_price_kes", "weight_kg", "volume_cm3"):
            if data.get(name) is not None and data[name] <= 0:
                self.add_error(name, "Must be more than 0.")
        if not data.get("slug") and data.get("sku"):
            data["slug"] = data["sku"].lower()
        if not data.get("specs"):
            data["specs"] = {}
        return data


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    form = ProductForm
    list_display = ["thumb", "sku", "name", "category", "brand", "base_price_kes", "available", "is_active"]
    list_display_links = ["thumb", "sku", "name"]
    list_editable = ["base_price_kes", "is_active"]
    list_filter = ["is_active", ("category", admin.RelatedOnlyFieldListFilter), ("brand", admin.RelatedOnlyFieldListFilter)]
    search_fields = ["sku", "name", "size_spec"]
    autocomplete_fields = ["brand", "category"]
    list_per_page = 50
    actions = ["put_on_sale", "take_off_sale"]
    readonly_fields = ["photo_preview", "stock_table", "created_at", "updated_at"]
    fieldsets = [
        (None, {"fields": ["sku", "name", "category", "brand", "size_spec", "unit_of_measure"]}),
        ("Price", {"fields": ["base_price_kes", "cost_price_kes"],
                   "description": "Bulk discounts and demand-based pricing are applied on top of the shelf price, "
                                  "never below cost + 5%."}),
        ("Photo", {"fields": ["photo_preview", "photo"]}),
        ("Delivery", {"fields": ["weight_kg", "volume_cm3"]}),
        ("Description", {"fields": ["description", "specs"], "classes": ["collapse"]}),
        ("Status", {"fields": ["is_active", "slug", "created_at", "updated_at"]}),
        ("Stock by branch", {"fields": ["stock_table"]}),
    ]

    def get_queryset(self, request):
        branch = staff_branch(request.user)
        f = Q(stock_levels__branch=branch) if branch else Q()
        return super().get_queryset(request).select_related("category", "brand").annotate(
            avail=Sum("stock_levels__available", filter=f))

    def get_fieldsets(self, request, obj=None):
        sets = super().get_fieldsets(request, obj)
        return sets if obj else [s for s in sets if s[0] != "Stock by branch"]

    @admin.display(description="")
    def thumb(self, obj):
        return photo_html(obj.sku)

    @admin.display(ordering="avail", description="in stock")
    def available(self, obj):
        n = obj.avail or 0
        return badge(str(n), "bad" if n <= 0 else "warn" if n <= 10 else "ok")

    @admin.display(description="current photo")
    def photo_preview(self, obj):
        if not obj or not obj.sku:
            return "Save the product first, or upload a photo now."
        entry = _manifest().get(obj.sku)
        note = ""
        if isinstance(entry, dict) and entry.get("illustrative"):
            note = format_html('<p class="mb-help">{}</p>',
                               "This is a stock photo for illustration. Upload your own photo to replace it.")
        return format_html("{}{}", photo_html(obj.sku, 160), note)

    @admin.display(description="stock")
    def stock_table(self, obj):
        rows = services.product_stock(obj.pk)
        add = reverse("admin:shop_inventorymovement_add")
        body = format_html_join("", """<tr><td>{}</td><td>{}</td><td>{}</td><td><strong>{}</strong></td><td>{}</td>
            <td><a class="button" href="{}?{}">Adjust stock</a></td></tr>""",
            ((r["branch"], r["on_hand"] or 0, r["reserved"] or 0, r["available"] or 0, r["reorder_level"] if r["reorder_level"] is not None else "-", add,
              urlencode({"branch": r["branch_id"], "product": obj.pk})) for r in rows))
        return format_html("""<table class="mb-table"><thead><tr><th>Branch</th><th>On hand</th><th>Reserved</th>
            <th>Available</th><th>Reorder at</th><th></th></tr></thead><tbody>{}</tbody></table>""", body)

    def save_model(self, request, obj, form, change):
        old_price = None
        if change:
