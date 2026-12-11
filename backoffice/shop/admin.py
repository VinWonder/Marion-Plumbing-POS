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
            old_price = Product.objects.filter(pk=obj.pk).values_list("base_price_kes", flat=True).first()
        obj.slug = obj.slug or obj.sku.lower()
        super().save_model(request, obj, form, change)
        if not change:
            services.ensure_inventory_rows(obj.pk)
        if not change or (old_price is not None and old_price != obj.base_price_kes):
            services.record_price_change(obj.pk, obj.base_price_kes)
        photo = form.cleaned_data.get("photo") if hasattr(form, "cleaned_data") else None
        if photo:
            try:
                save_product_photo(obj.sku, photo)
                messages.success(request, f"Photo for {obj.sku} is now on the shop.")
            except Exception as exc:                     # the product itself is saved either way
                messages.error(request, f"The product was saved but the photo failed: {exc}")

    def response_add(self, request, obj, post_url_continue=None):
        messages.info(request, "New products start with 0 stock at every branch. Use “Adjust stock” to receive stock.")
        return super().response_add(request, obj, post_url_continue)

    def has_delete_permission(self, request, obj=None):
        return False                                     # products are in past orders: take them off sale instead

    @admin.action(description="Put selected products on sale", permissions=["change"])
    def put_on_sale(self, request, queryset):
        n = queryset.update(is_active=True)
        self.message_user(request, f"{n} product(s) are on sale.", messages.SUCCESS)

    @admin.action(description="Take selected products off sale", permissions=["change"])
    def take_off_sale(self, request, queryset):
        n = queryset.update(is_active=False)
        self.message_user(request, f"{n} product(s) are hidden from the shop.", messages.SUCCESS)


# ----------------------------------------------------------------------------- stock
class ReorderLevelField(forms.IntegerField):
    def __init__(self, **kwargs):
        kwargs.setdefault("min_value", 0)
        kwargs.setdefault("max_value", services.MAX_REORDER_LEVEL)
        kwargs.setdefault("label", "Reorder at")
        super().__init__(**kwargs)


class StockLevelRowForm(forms.ModelForm):
    reorder_level = ReorderLevelField(widget=forms.NumberInput(attrs={"class": "mb-num", "style": "width:5.5em"}))

    class Meta:
        model = StockLevel
        fields = ["reorder_level"]


class ReorderLevelBulkForm(forms.Form):
    reorder_level = ReorderLevelField(help_text="Warn when available stock falls to this number or below. 0 turns the warning off.")


@admin.register(StockLevel)
class StockLevelAdmin(BranchScopedMixin, ReadOnlyAdmin):
    """Stock is read-only here (it changes through movements); only the reorder level is editable."""
    list_display = ["thumb", "sku", "product_name", "branch", "quantity_on_hand", "quantity_reserved", "available_badge",
                    "reorder_level", "adjust"]
    list_display_links = None
    list_filter = ["state", "branch", ("product__category", admin.RelatedOnlyFieldListFilter), "product_on_sale"]
    search_fields = ["product__sku", "product__name"]
    list_per_page = 100
    list_editable = ["reorder_level"]                   # Django shows/accepts it only with change permission
    actions = ["set_reorder_level"]
    fields = ["product", "branch", "quantity_on_hand", "quantity_reserved", "available", "reorder_level"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("product", "branch")

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("shop.view_stocklevel") or request.user.has_perm("shop.add_inventorymovement")

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("shop.change_stocklevel")

    def get_changelist_form(self, request, **kwargs):
        return StockLevelRowForm

    def get_form(self, request, obj=None, change=False, **kwargs):
        kwargs["form"] = StockLevelRowForm
        return super().get_form(request, obj, change, **kwargs)

    def get_readonly_fields(self, request, obj=None):
        return [f for f in self.fields if f != "reorder_level"]

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not self.has_change_permission(request):
            actions.pop("set_reorder_level", None)
        return actions

    def save_model(self, request, obj, form, change):
        # The view is not writable: update the inventory row it shows.
        if staff_branch(request.user) not in (None, obj.branch):
            raise PermissionDenied
        services.set_reorder_level(obj.branch_id, obj.product_id, obj.reorder_level)

    def log_change(self, request, obj, message):
        return None                                      # row ids are "branch:product" text; nothing useful to link

    @admin.action(description="Set the reorder level for the selected rows")
    def set_reorder_level(self, request, queryset):
        if not self.has_change_permission(request):
            raise PermissionDenied
        form = ReorderLevelBulkForm(request.POST if "apply" in request.POST else None)
        if form.is_valid():
            level = form.cleaned_data["reorder_level"]
            n = services.set_reorder_levels(list(queryset.values_list("branch_id", "product_id")), level)
            self.message_user(request, f"Reorder level set to {level} on {n} row(s).", messages.SUCCESS)
            return None
        return TemplateResponse(request, "admin/shop/stocklevel/set_reorder_level.html", {
            **self.admin_site.each_context(request),
            "title": "Set reorder level",
            "opts": self.model._meta,
            "form": form,
            "rows": queryset[:50],
            "count": queryset.count(),
            "selected": request.POST.getlist(helpers.ACTION_CHECKBOX_NAME),
            "select_across": request.POST.get("select_across", "0"),
            "action": "set_reorder_level",
        })

    @admin.display(description="")
    def thumb(self, obj):
        return photo_html(obj.product.sku, 36)

    @admin.display(ordering="product__sku", description="SKU")
    def sku(self, obj):
        return obj.product.sku

    @admin.display(ordering="product__name", description="product")
    def product_name(self, obj):
        return obj.product.name

    @admin.display(ordering="available", description="available")
    def available_badge(self, obj):
        tone = {"out_of_stock": "bad", "low_stock": "warn"}.get(obj.state, "ok")
        return badge(str(obj.available), tone)

    @admin.display(description="")
    def adjust(self, obj):
        url = reverse("admin:shop_inventorymovement_add") + "?" + urlencode({"branch": obj.branch_id, "product": obj.product_id})
        return format_html('<a class="button" href="{}">Adjust</a>', url)


class MovementForm(forms.ModelForm):
    reason = forms.ChoiceField(choices=[(k, MovementReason(k).label) for k in services.MANUAL_REASONS])
    delta_on_hand = forms.IntegerField(label="Quantity change",
                                       help_text="Positive adds stock (e.g. 50 received). Negative removes it (e.g. -2 damaged).")
    reference = forms.CharField(required=False, label="Reference / note",
                                help_text="Supplier invoice, transfer note, or why the count changed")

    class Meta:
        model = InventoryMovement
        fields = ["branch", "product", "reason", "delta_on_hand", "reference"]

    def clean(self):
        data = super().clean()
        if data.get("branch") and data.get("product") and data.get("reason") and data.get("delta_on_hand") is not None:
            try:
                services.validate_movement(data["branch"].id, data["product"].pk, data["delta_on_hand"], data["reason"])
            except ValidationError as exc:
                raise ValidationError(exc.messages) from None
        return data


@admin.register(InventoryMovement)
class InventoryMovementAdmin(BranchScopedMixin, admin.ModelAdmin):
    form = MovementForm
    list_display = ["created_at", "product", "branch", "reason", "delta_on_hand", "delta_reserved", "reference"]
    list_filter = ["reason", "branch", ("created_at", admin.DateFieldListFilter)]
    search_fields = ["product__sku", "product__name", "reference"]
    autocomplete_fields = ["product"]
    date_hierarchy = "created_at"
    list_per_page = 100

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("product", "branch")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "branch":
            branch = staff_branch(request.user)
            kwargs["queryset"] = Branch.objects.filter(pk=branch.pk) if branch else Branch.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_changeform_initial_data(self, request):
        initial = super().get_changeform_initial_data(request)
        branch = staff_branch(request.user)
        if branch and "branch" not in initial:
            initial["branch"] = branch.pk
        return initial

    def save_model(self, request, obj, form, change):
        reference = form.cleaned_data.get("reference") or ""
        reference = f"{reference} (by {request.user.get_username()})".strip()
        obj.pk = services.record_movement(obj.branch_id, obj.product_id, obj.delta_on_hand, obj.reason, reference)
        obj.reference = reference

    def response_add(self, request, obj, post_url_continue=None):
        if "_addanother" in request.POST:
            return super().response_add(request, obj, post_url_continue)
        stock = services.product_stock(obj.product_id)
        now = next((r["on_hand"] for r in stock if r["branch_id"] == obj.branch_id), None)
        self.message_user(request, f"{obj.product.sku} at {obj.branch.name}: {obj.delta_on_hand:+d}. Now {now} on hand.",
                          messages.SUCCESS)
        url = reverse("admin:shop_stocklevel_changelist") + "?" + urlencode({"q": obj.product.sku})
        return HttpResponseRedirect(url)

    def has_change_permission(self, request, obj=None):
        return False                                     # movements are a permanent record

    def has_delete_permission(self, request, obj=None):
        return False


# ----------------------------------------------------------------------------- orders
class PaymentInline(admin.TabularInline):
    model = Payment
    extra = 0
    can_delete = False
    fields = ["method", "status", "amount_kes", "payer_phone_e164", "mpesa_receipt_number", "result_desc",
              "initiated_at", "completed_at"]
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class FulfilmentFilter(admin.SimpleListFilter):
    title = "fulfilment"
    parameter_name = "fulfilment"

    def lookups(self, request, model_admin):
        return [("delivery", "Delivery"), ("pickup", "Pickup")]

    def queryset(self, request, queryset):
        if self.value() == "delivery":
            return queryset.filter(delivery_sub_county__isnull=False)
        if self.value() == "pickup":
            return queryset.filter(delivery_sub_county__isnull=True)
        return queryset


ORDER_ACTIONS = {
    "pack": "Start packing", "dispatch": "Mark dispatched", "deliver": "Mark delivered / collected",
    "cancel": "Cancel unpaid order", "refund": "Refund and restock",
}


@admin.register(Order)
class OrderAdmin(BranchScopedMixin, admin.ModelAdmin):
    branch_field = "fulfillment_branch"
    change_form_template = "admin/shop/order/change_form.html"
    list_display = ["order_number", "placed_at", "customer_name", "phone", "fulfillment_branch", "fulfilment",
                    "total", "status_badge"]
    list_filter = ["status", "fulfillment_branch", FulfilmentFilter, "channel", ("placed_at", admin.DateFieldListFilter)]
    search_fields = ["order_number", "customer__phone_e164", "customer__full_name"]
    date_hierarchy = "placed_at"
    list_per_page = 50
    inlines = [PaymentInline]
    actions = ["act_pack", "act_dispatch", "act_deliver", "act_cancel", "act_approve", "act_reject", "act_refund"]
    fields = ["status_badge", "status_reason", "customer_link", "delivery_info", "items_table", "money",
              "fulfillment_branch", "channel", "placed_at", "paid_at", "reservation_expires_at", "risk"]
    readonly_fields = [f for f in fields if f != "status_reason"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("customer", "fulfillment_branch", "delivery_sub_county")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    # -- columns
    @admin.display(ordering="customer__full_name", description="customer")
    def customer_name(self, obj):
        return obj.customer.full_name

    @admin.display(description="phone")
    def phone(self, obj):
        return "0" + obj.customer.phone_e164[-9:]

    @admin.display(description="fulfilment")
    def fulfilment(self, obj):
        return f"Delivery · {obj.delivery_sub_county.name}" if obj.delivery_sub_county_id else "Pickup"

    @admin.display(ordering="total_kes", description="total")
    def total(self, obj):
        return kes(obj.total_kes)

    @admin.display(ordering="status", description="status")
    def status_badge(self, obj):
        return badge(obj.get_status_display(), STATUS_TONE.get(obj.status, ""))

    # -- detail
    @admin.display(description="customer")
    def customer_link(self, obj):
        url = reverse("admin:shop_customer_change", args=[obj.customer_id])
        wa = "254" + obj.customer.phone_e164[-9:]
        return format_html('<a href="{}">{}</a> · 0{} · <a href="https://wa.me/{}?text={}" target="_blank" rel="noopener">WhatsApp</a>'
                           ' · {}', url, obj.customer.full_name, obj.customer.phone_e164[-9:], wa,
                           f"Hello {obj.customer.full_name.split()[0]}, this is Marion about order {obj.order_number}.",
                           obj.customer.get_kind_display())

    @admin.display(description="delivery")
    def delivery_info(self, obj):
        if not obj.delivery_sub_county_id:
            return format_html("Pickup at <strong>{}</strong>", obj.fulfillment_branch.name)
        address = str(obj.delivery_address) if obj.delivery_address_id else obj.delivery_sub_county.name
        d = getattr(obj, "delivery", None)
        extra = ""
        if d:
            extra = format_html(" · {} · {} km · fee {}{}{}", d.vehicle_class, d.distance_km, kes(d.quoted_fee_kes),
                                format_html(" · dispatched {}", timezone.localtime(d.dispatched_at).strftime("%d %b %H:%M")) if d.dispatched_at else "",
                                format_html(" · delivered {}", timezone.localtime(d.delivered_at).strftime("%d %b %H:%M")) if d.delivered_at else "")
        return format_html("<strong>{}</strong>{}", address, extra)

    @admin.display(description="items")
    def items_table(self, obj):
        lines = services.order_lines(obj.pk)
        body = format_html_join("", "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>",
                                ((photo_html(l["sku"], 36), format_html("{}<br><small>{}</small>", l["name"], l["sku"]),
                                  l["quantity"], kes(l["unit_price_kes"]), kes(l["line_total_kes"])) for l in lines))
        return format_html("""<table class="mb-table"><thead><tr><th></th><th>Product</th><th>Qty</th><th>Unit</th>
            <th>Line total</th></tr></thead><tbody>{}</tbody></table>""", body)

    @admin.display(description="money")
    def money(self, obj):
        return format_html("Subtotal {} · Delivery {} · Discount {} · <strong>Total {}</strong>", kes(obj.subtotal_kes),
                           kes(obj.delivery_fee_kes), kes(obj.discount_kes), kes(obj.total_kes))

    @admin.display(description="fraud risk")
    def risk(self, obj):
        if obj.fraud_score is None:
            return "-"
        p = float(obj.fraud_score)
        return badge(f"{p:.0%}", "bad" if p >= .5 else "warn" if p >= .2 else "ok")

    def save_model(self, request, obj, form, change):
        obj.save(update_fields=["status_reason"])       # only the note is edited here; status uses the buttons

    # -- status changes
    def _transition(self, request, orders, name):
        if not request.user.has_perm("shop.change_order"):
            raise PermissionDenied
        if name == "refund" and not request.user.has_perm("shop.refund_order"):
            raise PermissionDenied
        done, failed = [], []
        for order in orders:
            try:
                services.transition(order.pk, name, None, request.user)
                done.append(order.order_number)
            except ValidationError as exc:
                failed.append(" ".join(exc.messages))
        if done:
            self.message_user(request, f"{ORDER_ACTIONS[name]}: {', '.join(done)}", messages.SUCCESS)
            if name == "refund":
                self.message_user(request, "Stock is back on the shelf. Send the M-Pesa reversal or refund to the customer.",
                                  messages.WARNING)
        for msg in failed:
            self.message_user(request, msg, messages.ERROR)

    def _review(self, request, orders, decision):
        if not request.user.has_perm("shop.review_order"):
            raise PermissionDenied
        for order in orders:
            try:
                res = services.review_order(order.order_number, decision, f"{decision} by {request.user.get_username()}")
                msg = f"{order.order_number}: {res['status'].replace('_', ' ')}"
                if res.get("refund_due"):
                    msg += " - refund due"
                self.message_user(request, msg, messages.SUCCESS if decision == "approve" else messages.WARNING)
            except Exception as exc:
                self.message_user(request, f"{order.order_number}: {services.api_error_message(exc)}", messages.ERROR)

    @admin.action(description="Start packing (paid orders)")
    def act_pack(self, request, qs):
        self._transition(request, qs, "pack")

    @admin.action(description="Mark dispatched (delivery orders)")
    def act_dispatch(self, request, qs):
        self._transition(request, qs, "dispatch")

    @admin.action(description="Mark delivered / collected")
    def act_deliver(self, request, qs):
        self._transition(request, qs, "deliver")

    @admin.action(description="Cancel unpaid orders (releases reserved stock)")
    def act_cancel(self, request, qs):
        self._transition(request, qs, "cancel")

    @admin.action(description="Approve orders held for review")
    def act_approve(self, request, qs):
        self._review(request, qs, "approve")

    @admin.action(description="Reject orders held for review")
    def act_reject(self, request, qs):
        self._review(request, qs, "reject")

    @admin.action(description="Refund and restock paid orders")
    def act_refund(self, request, qs):
        self._transition(request, qs, "refund")

    def get_urls(self):
        return [path("<path:object_id>/do/<str:name>/", self.admin_site.admin_view(self.do_action),
                     name="shop_order_do")] + super().get_urls()

    def do_action(self, request, object_id, name):
        order = get_object_or_404(self.get_queryset(request), pk=object_id)
        if request.method != "POST":
            raise PermissionDenied
        if name in ("approve", "reject"):
            self._review(request, [order], name)
        elif name in ORDER_ACTIONS:
            self._transition(request, [order], name)
        return HttpResponseRedirect(reverse("admin:shop_order_change", args=[order.pk]))

    def render_change_form(self, request, context, *args, **kwargs):
        order = context.get("original")
        if order is not None:
            buttons = [(n, ORDER_ACTIONS[n]) for n in services.allowed_transitions(order)
                       if n != "refund" or request.user.has_perm("shop.refund_order")]
            if order.status == "held_for_review" and request.user.has_perm("shop.review_order"):
                buttons = [("approve", "Approve"), ("reject", "Reject")] + buttons
            context["order_buttons"] = buttons if request.user.has_perm("shop.change_order") else []
        return super().render_change_form(request, context, *args, **kwargs)


# ----------------------------------------------------------------------------- customers
class HasAccountFilter(admin.SimpleListFilter):
    title = "online account"
    parameter_name = "account"

    def lookups(self, request, model_admin):
        return [("yes", "Has an account"), ("no", "Guest only")]

    def queryset(self, request, queryset):
        if self.value() in ("yes", "no"):
            return queryset.filter(has_account=self.value() == "yes")
        return queryset


class CustomerForm(forms.ModelForm):
    class Meta:
        model = Customer
        fields = ["phone_e164", "full_name", "email", "kind", "kra_pin", "default_sub_county", "marketing_opt_in"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "phone_e164" in self.fields:
            self.fields["phone_e164"].help_text = "e.g. 0712 345 678"
        if "default_sub_county" in self.fields:
            self.fields["default_sub_county"].queryset = SubCounty.objects.select_related("county")

    def clean_phone_e164(self):
        from api.schemas import normalize_phone
        try:
            phone = normalize_phone(self.cleaned_data["phone_e164"])
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        if Customer.objects.filter(phone_e164=phone).exclude(pk=self.instance.pk).exists():
            raise ValidationError("A customer with this number already exists.")
        return phone

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip() or None
        if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            raise ValidationError("Check the email address")
        if email and Customer.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise ValidationError("Another customer already uses this email.")
        return email

    def clean_kra_pin(self):
        pin = (self.cleaned_data.get("kra_pin") or "").strip().upper() or None
        if pin and not re.match(r"^[AP][0-9]{9}[A-Z]$", pin):
            raise ValidationError("KRA PIN looks like A123456789B")
        return pin


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    form = CustomerForm
    change_form_template = "admin/shop/customer/change_form.html"
    list_display = ["full_name", "phone", "kind", "account", "order_count", "created_at"]
    list_filter = ["kind", HasAccountFilter, "marketing_opt_in"]
    search_fields = ["phone_e164", "full_name", "email"]
    list_per_page = 50
    readonly_fields = ["account_info", "recent_orders", "created_at"]
    actions = ["make_retail", "make_fundi", "make_contractor"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            n_orders=Count("orders"),
            has_account=Exists(CustomerCredential.objects.filter(customer=OuterRef("pk"))))

    def get_fieldsets(self, request, obj=None):
        main = ["phone_e164", "full_name", "email", "kind", "kra_pin", "default_sub_county", "marketing_opt_in"]
        if obj is None:
            return [(None, {"fields": main})]
        return [(None, {"fields": main}), ("Online account", {"fields": ["account_info"]}),
                ("Recent orders", {"fields": ["recent_orders", "created_at"]})]

    def get_readonly_fields(self, request, obj=None):
        return self.readonly_fields + (["phone_e164"] if obj else [])

    @admin.display(ordering="phone_e164", description="phone")
    def phone(self, obj):
        return "0" + obj.phone_e164[-9:]

    @admin.display(ordering="has_account", description="account", boolean=True)
    def account(self, obj):
        return obj.has_account

    @admin.display(ordering="n_orders", description="orders")
    def order_count(self, obj):
        return obj.n_orders

    @admin.display(description="online account")
    def account_info(self, obj):
        cred = CustomerCredential.objects.filter(customer=obj).first()
        if not cred:
            return "No online account. They can create one on the shop with this phone number."
        last = timezone.localtime(cred.last_login_at).strftime("%d %b %Y %H:%M") if cred.last_login_at else "never"
        locked = ""
        if cred.locked_until and cred.locked_until > timezone.now():
            locked = format_html(' · {}', badge("Locked after wrong passwords", "warn"))
        return format_html("Created {} · last sign-in {}{}", timezone.localtime(cred.created_at).strftime("%d %b %Y"),
                           last, locked)

    @admin.display(description="orders")
    def recent_orders(self, obj):
        orders = obj.orders.select_related("fulfillment_branch").order_by("-placed_at")[:10]
        if not orders:
            return "No orders yet."
        body = format_html_join("", '<tr><td><a href="{}">{}</a></td><td>{}</td><td>{}</td><td>{}</td></tr>',
                                ((reverse("admin:shop_order_change", args=[o.pk]), o.order_number,
                                  timezone.localtime(o.placed_at).strftime("%d %b %Y"), kes(o.total_kes),
                                  badge(o.get_status_display(), STATUS_TONE.get(o.status, ""))) for o in orders))
        more = reverse("admin:shop_order_changelist") + "?" + urlencode({"q": obj.phone_e164})
        return format_html("""<table class="mb-table"><tbody>{}</tbody></table><p><a href="{}">All orders from this customer</a></p>""",
                           body, more)

    def save_model(self, request, obj, form, change):
        obj.email = obj.email or None
        if change:
            obj.save(update_fields=["full_name", "email", "kind", "kra_pin", "default_sub_county", "marketing_opt_in",
                                    "updated_at"])
        else:
            super().save_model(request, obj, form, change)

    def has_delete_permission(self, request, obj=None):
        return False

    def _set_kind(self, request, qs, kind, label):
        n = qs.update(kind=kind)
        self.message_user(request, f"{n} customer(s) now on {label} prices.", messages.SUCCESS)

    @admin.action(description="Set price tier: Retail", permissions=["change"])
    def make_retail(self, request, qs):
        self._set_kind(request, qs, "retail", "retail")

    @admin.action(description="Set price tier: Fundi (trade)", permissions=["change"])
    def make_fundi(self, request, qs):
        self._set_kind(request, qs, "fundi", "fundi")

    @admin.action(description="Set price tier: Contractor (trade)", permissions=["change"])
    def make_contractor(self, request, qs):
        self._set_kind(request, qs, "contractor", "contractor")

    def get_urls(self):
        return [path("<path:object_id>/reset-password/", self.admin_site.admin_view(self.reset_password),
                     name="shop_customer_reset_password")] + super().get_urls()

    def reset_password(self, request, object_id):
        if request.method != "POST" or not request.user.has_perm("shop.reset_customer_password"):
            raise PermissionDenied
        customer = get_object_or_404(Customer, pk=object_id)
        try:
            res = services.reset_customer_password(customer.phone_e164)
            self.message_user(request, format_html(
                "Temporary password for {}: <code class=\"mb-code\">{}</code>. Send it to them on WhatsApp and ask them to "
                "change it under Account › Password &amp; sign out. It is not shown again.",
                customer.full_name, res["temporary_password"]), messages.WARNING)
        except Exception as exc:
            self.message_user(request, services.api_error_message(exc), messages.ERROR)
        return HttpResponseRedirect(reverse("admin:shop_customer_change", args=[customer.pk]))

    def render_change_form(self, request, context, *args, **kwargs):
        obj = context.get("original")
        context["can_reset_password"] = bool(
            obj and request.user.has_perm("shop.reset_customer_password")
            and CustomerCredential.objects.filter(customer=obj).exists())
        return super().render_change_form(request, context, *args, **kwargs)


# ----------------------------------------------------------------------------- plumber requests
@admin.register(QuoteRequest)
class QuoteRequestAdmin(admin.ModelAdmin):
    list_display = ["created_at", "contact_name", "phone", "service_type", "sub_county", "suggested", "priority", "status"]
    list_editable = ["priority", "status"]
    list_filter = ["status", "service_type", "priority", "predicted_priority"]
    search_fields = ["contact_name", "contact_phone_e164", "description"]
    date_hierarchy = "created_at"
    fields = ["status", "priority", "suggested", "contact", "sub_county", "service_type", "description",
              "estimated_budget_kes", "channel", "created_at", "first_response_at"]
    readonly_fields = ["suggested", "contact", "sub_county", "service_type", "description", "estimated_budget_kes",
                       "channel", "created_at", "first_response_at"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("sub_county")

    @admin.display(ordering="contact_phone_e164", description="phone")
    def phone(self, obj):
        return "0" + obj.contact_phone_e164[-9:]

    @admin.display(description="contact")
    def contact(self, obj):
        wa = "254" + obj.contact_phone_e164[-9:]
        return format_html('{} · 0{} · <a href="https://wa.me/{}" target="_blank" rel="noopener">WhatsApp</a>',
                           obj.contact_name, obj.contact_phone_e164[-9:], wa)

    @admin.display(ordering="predicted_priority", description="suggested")
    def suggested(self, obj):
        if not obj.predicted_priority:
            return "-"
        tone = {"high": "bad", "medium": "warn", "low": "ok"}[obj.predicted_priority]
        score = f" ({float(obj.priority_score):.0%})" if obj.priority_score is not None else ""
        return badge(obj.get_predicted_priority_display() + score, tone)

    def save_model(self, request, obj, form, change):
        if obj.status != "new" and not obj.first_response_at:
            obj.first_response_at = timezone.now()
        obj.save(update_fields=["status", "priority", "first_response_at"])

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# ----------------------------------------------------------------------------- branches + staff
BRANCH_CODE_RE = re.compile(r"^[A-Z]{2,6}$")
KENYA_LAT, KENYA_LNG = (-4.8, 5.1), (33.9, 42.0)


class BranchForm(forms.ModelForm):
    code = forms.CharField(max_length=6, help_text="2 to 6 capital letters, e.g. THK for Thika. Can't be changed later.")
    sub_county = forms.ModelChoiceField(SubCounty.objects.select_related("county"), label="Area",
                                        help_text="Used for delivery pricing and to find the nearest branch")
    lat = forms.FloatField(label="Latitude", help_text="From Google Maps: right-click the shop, copy the first number")
    lng = forms.FloatField(label="Longitude", help_text="The second number, e.g. 36.82")
    copy_levels_from = forms.ModelChoiceField(
        Branch.objects.filter(is_active=True), required=False, label="Copy reorder levels from",
        help_text="Optional. Start this branch with the same low-stock warnings as an existing branch.")

    class Meta:
        model = Branch
        fields = ["code", "name", "sub_county", "street_address", "whatsapp_e164", "lat", "lng", "is_active"]

    def clean_code(self):
        if self.instance.pk:
            return self.instance.code
        code = self.cleaned_data["code"].strip().upper()
        if not BRANCH_CODE_RE.match(code):
            raise ValidationError("Use 2 to 6 letters, e.g. THK")
        if Branch.objects.filter(code=code).exists():
            raise ValidationError("Another branch already uses this code.")
        return code

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        if Branch.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise ValidationError("Another branch already has this name.")
        return name

    def clean_whatsapp_e164(self):
        value = re.sub(r"[\s\-()]", "", self.cleaned_data["whatsapp_e164"])
        if re.match(r"^0[17]\d{8}$", value):
            value = "+254" + value[1:]
        elif re.match(r"^254[17]\d{8}$", value):
            value = "+" + value
        if not re.match(r"^\+254[17]\d{8}$", value):
            raise ValidationError("Use a Kenyan mobile number, e.g. 0712 345 678")
        return value

    def clean_lat(self):
        lat = self.cleaned_data["lat"]
        if not KENYA_LAT[0] <= lat <= KENYA_LAT[1]:
            raise ValidationError("That latitude is outside Kenya (Nairobi is about -1.28).")
        return lat

    def clean_lng(self):
        lng = self.cleaned_data["lng"]
        if not KENYA_LNG[0] <= lng <= KENYA_LNG[1]:
            raise ValidationError("That longitude is outside Kenya (Nairobi is about 36.82).")
        return lng

    def clean(self):
        data = super().clean()
        inst = self.instance
        if inst.pk and inst.is_active and data.get("is_active") is False:
            if inst.code == services.default_branch_code():
                raise ValidationError("This is the shop's main branch (used when a customer hasn't picked one), "
                                      "so it can't be closed. Change DEFAULT_BRANCH_CODE first.")
            work = services.branch_open_work(inst.pk)
            if work["open_orders"]:
                raise ValidationError(f"This branch still has {work['open_orders']} open order(s). "
                                      "Finish or cancel them before closing it.")
        return data


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    form = BranchForm
    list_display = ["name", "code", "sub_county", "street_address", "whatsapp_e164", "is_active"]
    list_filter = ["is_active"]
    search_fields = ["name", "code", "street_address"]

    def get_fields(self, request, obj=None):
        fields = ["code", "name", "sub_county", "street_address", "whatsapp_e164", "lat", "lng", "is_active"]
        return fields + ["copy_levels_from"] if obj is None else fields

    def get_readonly_fields(self, request, obj=None):
        return ["code"] if obj else []

    def has_delete_permission(self, request, obj=None):
        return False                                     # orders and stock history point at branches: close instead

    def save_model(self, request, obj, form, change):
        work = services.branch_open_work(obj.pk) if change and not obj.is_active else None
        with transaction.atomic():
            if change:
                obj.save(update_fields=["name", "sub_county", "street_address", "whatsapp_e164", "lat", "lng",
                                        "is_active"])
            else:
                obj.save()
            created = services.setup_branch_stock(obj.pk, getattr(form.cleaned_data.get("copy_levels_from"), "pk", None)) \
                if obj.is_active else 0
        if not change:
            self.message_user(request, f"{obj.name} is open with {created} products at 0 stock. "
                                       "Record deliveries under Adjust stock, and assign staff under Users.",
                              messages.SUCCESS)
        elif created:
            self.message_user(request, f"Added {created} missing stock row(s) for {obj.name}.", messages.INFO)
        if work and work["units_on_hand"]:
            self.message_user(request, f"{obj.name} is closed but still holds {work['units_on_hand']} units. "
                                       "Transfer them out under Adjust stock.", messages.WARNING)


class StaffProfileInline(admin.StackedInline):
    model = StaffProfile
    can_delete = False
    extra = 0
    max_num = 1
    verbose_name_plural = "Branch"

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "branch":
            kwargs["queryset"] = Branch.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


admin.site.unregister(User)


@admin.register(User)
class StaffUserAdmin(BaseUserAdmin):
    inlines = [StaffProfileInline]
    list_display = ["username", "first_name", "last_name", "branch", "role", "is_active", "last_login"]
    list_filter = ["is_active", "groups", "is_superuser"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("marion_profile__branch").prefetch_related("groups")

    @admin.display(description="branch")
    def branch(self, obj):
        p = getattr(obj, "marion_profile", None)
        return p.branch.name if p and p.branch_id else "All branches"

    @admin.display(description="role")
    def role(self, obj):
        if obj.is_superuser:
            return "Owner (everything)"
        return ", ".join(g.name for g in obj.groups.all()) or "-"

    def save_model(self, request, obj, form, change):
        obj.is_staff = True                              # everyone created here signs in to the back office
        super().save_model(request, obj, form, change)


# ----------------------------------------------------------------------------- flash sales
def _local_dt_field(label):
    return forms.DateTimeField(label=label, input_formats=["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"],
                               widget=forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"))


class FlashSaleForm(forms.ModelForm):
    discount_pct = forms.DecimalField(
        label="Discount %", required=False, min_value=Decimal("1"), max_value=Decimal("90"), decimal_places=1,
        widget=forms.NumberInput(attrs={"step": "0.5", "placeholder": "e.g. 15"}),
        help_text="Type how much to take off and the flash price is worked out from today's selling price. "
                  "Or type the flash price yourself and the % is shown here.")
    starts_at = _local_dt_field("Starts")
    ends_at = _local_dt_field("Ends")

    class Meta:
        model = FlashSale
        fields = ["product", "branch", "discount_pct", "sale_price_kes", "starts_at", "ends_at", "units_cap", "is_active"]

    MAX_DAYS = 14

    class Media:
        js = ["backoffice/flash_form.js"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "product" in self.fields:                     # absent when locked (orders already used the sale)
            self.fields["product"].queryset = Product.objects.filter(is_active=True)
        if "branch" in self.fields:
            self.fields["branch"].queryset = Branch.objects.filter(is_active=True)
            self.fields["branch"].empty_label = "All branches"
            self.fields["branch"].help_text = ("Pick one branch, or leave it on All branches. Customers only see the sale "
                                               "while they are shopping at that branch.")
        if "sale_price_kes" in self.fields:
            self.fields["sale_price_kes"].required = False      # may come from the discount % instead
            self.fields["sale_price_kes"].help_text = "Your flash price. Any price below today's selling price is allowed."
            if self.instance.pk:
                self.fields["sale_price_kes"].help_text = (
                    f"Currently set to {kes(self.instance.sale_price_kes)} "
                    f"(list price {kes(self.instance.product.base_price_kes)}). Change it to any lower price.")
        else:
            self.fields.pop("discount_pct", None)               # price is locked: nothing to work out
        if not self.instance.pk:
            now = timezone.localtime().replace(second=0, microsecond=0)
            self.initial.setdefault("starts_at", now)
            self.initial.setdefault("ends_at", now.replace(hour=23, minute=59))

    def clean(self):
        data = super().clean()
        inst = self.instance if self.instance.pk else None      # locked fields aren't posted once orders exist
        product = data.get("product", inst.product if inst else None)
        price = data.get("sale_price_kes", inst.sale_price_kes if inst else None)
        start = data.get("starts_at", inst.starts_at if inst else None)
        end = data.get("ends_at")
        pct = data.get("discount_pct")
        if "sale_price_kes" in data and price is None:
            if product and pct:                      # no browser script ran: work it out from the list price
                price = data["sale_price_kes"] = (product.base_price_kes * (100 - pct) / 100).quantize(Decimal("1"))
            else:
                self.add_error("sale_price_kes", "Enter a flash price or a discount %.")
        if product and price is not None and "sale_price_kes" in data:
            if price >= product.base_price_kes:
                self.add_error("sale_price_kes", f"A flash price must be below the shelf price ({kes(product.base_price_kes)}).")
        if start and end:
            if end <= start:
                self.add_error("ends_at", "The sale must end after it starts.")
            elif (end - start).days >= self.MAX_DAYS:
                self.add_error("ends_at", f"Keep a flash sale under {self.MAX_DAYS} days.")
            if not self.instance.pk and end <= timezone.now():
                self.add_error("ends_at", "This end time has already passed.")
        if product and start and end and data.get("is_active", True):
            branch = data.get("branch", inst.branch if inst else None)
            clash = services.overlapping_flash_sale(product.pk, branch.pk if branch else None, start, end, self.instance.pk)
            if clash:
                raise ValidationError(f"{product.sku} already has a flash sale at that time (sale #{clash}). "
                                      "Change the times or switch the other one off.")
        return data


class FlashWhenFilter(admin.SimpleListFilter):
    title = "when"
    parameter_name = "when"

    def lookups(self, request, model_admin):
        return [("live", "Running now"), ("upcoming", "Coming up"), ("ended", "Ended")]

    def queryset(self, request, qs):
        now = timezone.now()
        if self.value() == "live":
            return qs.filter(is_active=True, starts_at__lte=now, ends_at__gt=now)
        if self.value() == "upcoming":
            return qs.filter(is_active=True, starts_at__gt=now)
        if self.value() == "ended":
            return qs.filter(Q(ends_at__lte=now) | Q(is_active=False))
        return qs


@admin.register(FlashSale)
class FlashSaleAdmin(admin.ModelAdmin):
    form = FlashSaleForm
    list_display = ["thumb", "product_sku", "product_name", "where", "price", "window", "sold_bar", "status"]
    list_display_links = ["product_sku", "product_name"]
    list_filter = [FlashWhenFilter, "branch"]
    search_fields = ["product__sku", "product__name"]
    autocomplete_fields = []
    actions = ["stop_now"]
    date_hierarchy = "starts_at"

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related("product", "branch")
        branch = staff_branch(request.user)
        return qs.filter(Q(branch=branch) | Q(branch__isnull=True)) if branch else qs

    def get_changelist_instance(self, request):
        cl = super().get_changelist_instance(request)
        self._sold = services.flash_sold([s.pk for s in cl.result_list])
        return cl

    def get_urls(self):
        return [path("price-info/", self.admin_site.admin_view(self.price_info), name="shop_flashsale_price_info")] \
            + super().get_urls()

    def price_info(self, request):
        """What the form's price panel needs: list price, floor, and the branches whose live price to look up."""
        from django.http import JsonResponse
        product = get_object_or_404(Product, pk=request.GET.get("product"), is_active=True)
        branches = Branch.objects.filter(is_active=True).order_by("id")
        if request.GET.get("branch"):
            branches = branches.filter(pk=request.GET["branch"])
        mine = staff_branch(request.user)
        if mine:
            branches = branches.filter(pk=mine.pk)
        return JsonResponse({"sku": product.sku, "slug": product.slug, "base_price_kes": float(product.base_price_kes),
                             "cost_kes": float(product.cost_price_kes),
                             "branches": [{"id": b.pk, "name": b.name} for b in branches]})

    def get_readonly_fields(self, request, obj=None):
        if obj and services.flash_has_orders(obj.pk):
            return ["product", "branch", "sale_price_kes", "starts_at"]   # orders already carry this price
        return []

    def has_delete_permission(self, request, obj=None):
        if obj is not None and services.flash_has_orders(obj.pk):
            return False
        return super().has_delete_permission(request, obj)

    @admin.display(description="")
    def thumb(self, obj):
        return photo_html(obj.product.sku, 36)

    @admin.display(ordering="product__sku", description="SKU")
    def product_sku(self, obj):
        return obj.product.sku

    @admin.display(ordering="product__name", description="product")
    def product_name(self, obj):
        return obj.product.name

    @admin.display(ordering="branch", description="branch")
    def where(self, obj):
        return obj.branch.name if obj.branch else "All branches"

    @admin.display(ordering="sale_price_kes", description="price")
    def price(self, obj):
        base = obj.product.base_price_kes
        off = round((1 - obj.sale_price_kes / base) * 100) if base else 0
        return format_html('<strong>{}</strong> <s class="mb-muted">{}</s> <span class="mb-badge bad">-{}%</span>',
                           kes(obj.sale_price_kes), kes(base), off)

    @admin.display(ordering="starts_at", description="runs")
    def window(self, obj):
        a, b = timezone.localtime(obj.starts_at), timezone.localtime(obj.ends_at)
        same = a.date() == b.date()
        return f"{a:%d %b %H:%M} – {b:%H:%M}" if same else f"{a:%d %b %H:%M} – {b:%d %b %H:%M}"

    @admin.display(description="sold")
    def sold_bar(self, obj):
        sold = getattr(self, "_sold", {}).get(obj.pk, 0)
        if not obj.units_cap:
            return f"{sold} (no limit)"
        pct = min(100, round(sold * 100 / obj.units_cap))
        return format_html('<div class="mb-meter" title="{}%"><span style="width:{}%"></span></div> {} / {}',
                           pct, pct, sold, obj.units_cap)

    @admin.display(description="status")
    def status(self, obj):
        now = timezone.now()
        sold = getattr(self, "_sold", {}).get(obj.pk, 0)
        if not obj.is_active:
            return badge("Switched off", "bad")
        if obj.ends_at <= now:
            return badge("Ended", "done")
        if obj.starts_at > now:
            return badge("Coming up", "wait")
        if obj.units_cap and sold >= obj.units_cap:
            return badge("Sold out", "warn")
        return badge("Live", "ok")

    @admin.action(description="Stop the selected sales now")
    def stop_now(self, request, queryset):
        n = queryset.filter(is_active=True, ends_at__gt=timezone.now()).update(is_active=False)
        self.message_user(request, f"{n} sale(s) stopped. The shop goes back to normal prices within a minute.",
                          messages.SUCCESS)

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        self.message_user(request, "Prices on the shop update within a minute.", messages.INFO)


# ----------------------------------------------------------------------------- reviews
@admin.register(ProductReview)
class ProductReviewAdmin(admin.ModelAdmin):
    list_display = ["created_at", "product_sku", "stars", "title", "display_name", "replied", "is_published"]
    list_display_links = ["created_at", "title"]
    list_filter = ["is_published", "rating"]
    search_fields = ["product__sku", "product__name", "title", "body", "display_name"]
    date_hierarchy = "created_at"
    fields = ["product", "customer_link", "stars", "title", "body", "display_name", "created_at", "is_published",
              "staff_reply"]
    readonly_fields = ["product", "customer_link", "stars", "title", "body", "display_name", "created_at"]
    actions = ["hide", "publish"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("product", "customer")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False                                     # hide instead, so the customer's words are kept

    @admin.display(ordering="product__sku", description="product")
    def product_sku(self, obj):
        return obj.product.sku

    @admin.display(ordering="rating", description="rating")
    def stars(self, obj):
        return format_html('<span class="mb-stars" title="{} of 5">{}<span class="off">{}</span></span>',
                           obj.rating, "★" * obj.rating, "★" * (5 - obj.rating))

    @admin.display(description="customer")
    def customer_link(self, obj):
        url = reverse("admin:shop_customer_change", args=[obj.customer_id])
        return format_html('<a href="{}">{}</a>', url, obj.customer.full_name)

    @admin.display(boolean=True, description="replied")
    def replied(self, obj):
        return bool(obj.staff_reply)

    def save_model(self, request, obj, form, change):
        obj.staff_reply = (obj.staff_reply or "").strip() or None
        if obj.staff_reply and len(obj.staff_reply) > 1000:
            raise ValidationError("Keep the reply under 1000 characters.")
        obj.save(update_fields=["is_published", "staff_reply"])

    @admin.action(description="Hide the selected reviews from the shop")
    def hide(self, request, queryset):
        n = queryset.update(is_published=False)
        self.message_user(request, f"{n} review(s) hidden.", messages.SUCCESS)

    @admin.action(description="Show the selected reviews on the shop")
    def publish(self, request, queryset):
        n = queryset.update(is_published=True)
        self.message_user(request, f"{n} review(s) published.", messages.SUCCESS)


# ----------------------------------------------------------------------------- back-in-stock requests
class AlertReadyFilter(admin.SimpleListFilter):
    title = "status"
    parameter_name = "ready"

    def lookups(self, request, model_admin):
        return [("yes", "Back in stock: tell them"), ("waiting", "Still waiting for stock"), ("done", "Already told")]

    def queryset(self, request, qs):
        stock = Exists(StockLevel.objects.filter(branch_id=OuterRef("branch_id"), product_id=OuterRef("product_id"),
                                                 available__gt=0))
        if self.value() == "yes":
            return qs.filter(stock, notified_at__isnull=True)
        if self.value() == "waiting":
            return qs.filter(~stock, notified_at__isnull=True)
        if self.value() == "done":
            return qs.filter(notified_at__isnull=False)
        return qs


@admin.register(StockAlert)
class StockAlertAdmin(BranchScopedMixin, admin.ModelAdmin):
    list_display = ["created_at", "thumb", "product_name", "branch", "phone", "available_now", "notify"]
    list_display_links = None
    list_filter = [AlertReadyFilter, "branch"]
    search_fields = ["product__sku", "product__name", "phone_e164"]
    actions = ["mark_notified"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("product", "branch")

    def get_changelist_instance(self, request):
        cl = super().get_changelist_instance(request)
        self._avail = services.alert_availability([a.pk for a in cl.result_list])
        return cl

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [path("<int:pk>/notify/", self.admin_site.admin_view(self.notify_view), name="shop_stockalert_notify")] \
            + super().get_urls()

    @admin.display(description="")
    def thumb(self, obj):
        return photo_html(obj.product.sku, 36)

    @admin.display(ordering="product__name", description="product")
    def product_name(self, obj):
        return obj.product.name

    @admin.display(ordering="phone_e164", description="phone")
    def phone(self, obj):
        return "0" + obj.phone_e164[-9:]

    @admin.display(description="available now")
    def available_now(self, obj):
        n = getattr(self, "_avail", {}).get(obj.pk, 0)
        return badge(str(n), "ok" if n > 0 else "bad")

    @admin.display(description="")
    def notify(self, obj):
        if obj.notified_at:
            return format_html('<span class="mb-muted">Told {}</span>', timezone.localtime(obj.notified_at).strftime("%d %b %H:%M"))
        if getattr(self, "_avail", {}).get(obj.pk, 0) <= 0:
            return format_html('<span class="mb-muted">{}</span>', "Waiting for stock")
        url = reverse("admin:shop_stockalert_notify", args=[obj.pk])
        return format_html('<a class="button" href="{}" target="_blank" rel="noopener">Tell on WhatsApp</a>', url)

    def notify_view(self, request, pk):
        """Mark the request as handled and open WhatsApp with the message ready to send."""
        if not self.has_change_permission(request):
            raise PermissionDenied
        alert = get_object_or_404(self.get_queryset(request), pk=pk)
        link = f"{settings.STOREFRONT_URL}#/product/{alert.product.slug}"
        text = (f"Hello from Marion Plumbing. {alert.product.name} is back in stock at {alert.branch.name}. "
                f"Order here: {link}")
        if not alert.notified_at:
            StockAlert.objects.filter(pk=pk).update(notified_at=timezone.now())
        return HttpResponseRedirect(f"https://wa.me/{alert.phone_e164.lstrip('+')}?{urlencode({'text': text})}")

    @admin.action(description="Mark the selected requests as told")
    def mark_notified(self, request, queryset):
        n = queryset.filter(notified_at__isnull=True).update(notified_at=timezone.now())
        self.message_user(request, f"{n} request(s) marked as told.", messages.SUCCESS)
