"""Shop tables mapped for the back office.

Everything except StaffProfile is `managed = False`: database/schema.sql owns these tables and Django never
migrates them. Generated columns (order totals, line totals, min price, search document) are either left out
or declared as GeneratedField so Django never writes them. Stock is never edited directly: every change is an
InventoryMovement, and a database trigger applies it to `inventory` and pushes it to the live storefront.
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.db.models import F
from django.utils import timezone


class CustomerKind(models.TextChoices):
    RETAIL = "retail", "Retail"
    FUNDI = "fundi", "Fundi (trade)"
    CONTRACTOR = "contractor", "Contractor (trade)"
    CORPORATE = "corporate", "Corporate"


class OrderStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    AWAITING_PAYMENT = "awaiting_payment", "Awaiting payment"
    PAID = "paid", "Paid"
    PROCESSING = "processing", "Packing"
    DISPATCHED = "dispatched", "Dispatched"
    DELIVERED = "delivered", "Delivered / collected"
    CANCELLED = "cancelled", "Cancelled"
    REFUNDED = "refunded", "Refunded"
    HELD_FOR_REVIEW = "held_for_review", "Held for review"


class Channel(models.TextChoices):
    WEB = "web", "Website"
    WHATSAPP = "whatsapp", "WhatsApp"
    POS = "pos", "Counter"
    PHONE = "phone", "Phone"


class MovementReason(models.TextChoices):
    PURCHASE_RECEIPT = "purchase_receipt", "Stock received from supplier"
    SALE = "sale", "Sale"
    RETURN = "return", "Customer return"
    TRANSFER_IN = "transfer_in", "Transfer in from another branch"
    TRANSFER_OUT = "transfer_out", "Transfer out to another branch"
    ADJUSTMENT = "adjustment", "Stock-take adjustment / damage"
    RESERVATION = "reservation", "Reserved for an order"
    RESERVATION_RELEASE = "reservation_release", "Reservation released"


class LeadStatus(models.TextChoices):
    NEW = "new", "New"
    CONTACTED = "contacted", "Contacted"
    QUOTED = "quoted", "Quoted"
    WON = "won", "Won"
    LOST = "lost", "Lost"


class Priority(models.TextChoices):
    LOW = "low", "Low"
    MEDIUM = "medium", "Medium"
    HIGH = "high", "High"


SERVICE_TYPES = [
    ("emergency_leak", "Emergency leak"), ("new_installation", "New installation"),
    ("bathroom_renovation", "Bathroom renovation"), ("borehole_pump", "Borehole pump"),
    ("water_tank", "Water tank"), ("drainage_unblock", "Drainage unblock"),
    ("bulk_supply", "Bulk supply"), ("maintenance_contract", "Maintenance contract"),
]


# ----------------------------------------------------------------------------- places
class County(models.Model):
    id = models.SmallIntegerField(primary_key=True)
    name = models.TextField()
    region = models.TextField()

    class Meta:
        managed = False
        db_table = "counties"
        ordering = ["name"]
        verbose_name_plural = "counties"

    def __str__(self) -> str:
        return self.name


class SubCounty(models.Model):
    county = models.ForeignKey(County, models.DO_NOTHING)
    name = models.TextField()

    class Meta:
        managed = False
        db_table = "sub_counties"
        ordering = ["name"]
        verbose_name = "area"

    def __str__(self) -> str:
        return f"{self.name}, {self.county.name}" if self.county_id else self.name


class Branch(models.Model):
    code = models.TextField(unique=True)
    name = models.TextField()
    sub_county = models.ForeignKey(SubCounty, models.DO_NOTHING, verbose_name="area")
    street_address = models.TextField()
    lat = models.FloatField()
    lng = models.FloatField()
    whatsapp_e164 = models.TextField("WhatsApp number", help_text="Format +2547XXXXXXXX")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        managed = False
        db_table = "branches"
        ordering = ["name"]
        verbose_name_plural = "branches"

    def __str__(self) -> str:
        return self.name


# ----------------------------------------------------------------------------- catalogue
class Brand(models.Model):
    name = models.TextField(unique=True)

    class Meta:
        managed = False
        db_table = "brands"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Category(models.Model):
    parent = models.ForeignKey("self", models.DO_NOTHING, null=True, blank=True, related_name="children",
                               help_text="Leave empty for a top-level category")
    slug = models.SlugField(unique=True)
    name = models.TextField()

    class Meta:
        managed = False
        db_table = "categories"
        ordering = ["name"]
        verbose_name_plural = "categories"

    def __str__(self) -> str:
        return f"{self.parent.name} › {self.name}" if self.parent_id else self.name


class Product(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sku = models.CharField("SKU", max_length=40, unique=True, help_text="Capitals, digits and dashes, e.g. VAL-SC12")
    name = models.TextField()
    slug = models.SlugField(unique=True, blank=True, help_text="Web address. Leave empty to use the SKU.")
    brand = models.ForeignKey(Brand, models.DO_NOTHING, null=True, blank=True)
    category = models.ForeignKey(Category, models.DO_NOTHING)
    description = models.TextField(blank=True, default="")
    unit_of_measure = models.CharField(max_length=20, default="pc", help_text="pc, m, roll, kg, ...")
    size_spec = models.CharField("size", max_length=60, null=True, blank=True, help_text='e.g. 1/2", 20mm, 1000L')
    weight_kg = models.DecimalField("weight (kg)", max_digits=8, decimal_places=3, help_text="Used to price delivery")
    volume_cm3 = models.DecimalField("volume (cm³)", max_digits=12, decimal_places=2, help_text="Used to pick the delivery vehicle")
    base_price_kes = models.DecimalField("price (KES)", max_digits=12, decimal_places=2,
                                         help_text="Shelf price before bulk discounts")
    cost_price_kes = models.DecimalField("cost (KES)", max_digits=12, decimal_places=2,
                                         help_text="What we pay. Prices never go below cost + 5%.")
    specs = models.JSONField(default=dict, blank=True, help_text='Extra details, e.g. {"pressure": "PN20"}')
    is_active = models.BooleanField("on sale", default=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "products"
        ordering = ["sku"]

    def __str__(self) -> str:
        return f"{self.sku} · {self.name}"


class StockLevel(models.Model):
    """Read-only view backoffice.stock_levels (one row per branch and product)."""
    id = models.TextField(primary_key=True)
    branch = models.ForeignKey(Branch, models.DO_NOTHING)
    product = models.ForeignKey(Product, models.DO_NOTHING, related_name="stock_levels")
    quantity_on_hand = models.IntegerField("on hand")
    quantity_reserved = models.IntegerField("reserved")
    available = models.IntegerField()
    reorder_level = models.IntegerField()
    state = models.TextField()
    product_on_sale = models.BooleanField()
    updated_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "stock_levels"
        ordering = ["available"]
        verbose_name = "stock level"

    def __str__(self) -> str:
        return f"{self.product.sku} @ {self.branch.name}"


class InventoryMovement(models.Model):
    id = models.BigAutoField(primary_key=True)
    branch = models.ForeignKey(Branch, models.DO_NOTHING)
    product = models.ForeignKey(Product, models.DO_NOTHING)
    delta_on_hand = models.IntegerField("change on hand", default=0)
    delta_reserved = models.IntegerField("change reserved", default=0, editable=False)
    reason = models.CharField(max_length=30, choices=MovementReason.choices)
    reference = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        managed = False
        db_table = "inventory_movements"
        ordering = ["-created_at"]
        verbose_name = "stock movement"

    def __str__(self) -> str:
        return f"{self.get_reason_display()} {self.delta_on_hand:+d} {self.product_id}"


# ----------------------------------------------------------------------------- customers
class Customer(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    phone_e164 = models.TextField("phone", unique=True)
    email = models.TextField(null=True, blank=True)
    full_name = models.TextField()
    kind = models.CharField("price tier", max_length=20, choices=CustomerKind.choices, default=CustomerKind.RETAIL,
                            help_text="Fundi, contractor and corporate customers get trade pricing")
    kra_pin = models.CharField("KRA PIN", max_length=11, null=True, blank=True)
    default_sub_county = models.ForeignKey(SubCounty, models.DO_NOTHING, null=True, blank=True, verbose_name="usual area")
    marketing_opt_in = models.BooleanField("accepts deals by SMS/email", default=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "customers"
        ordering = ["-created_at"]
        permissions = [("reset_customer_password", "Can reset a customer's online password")]

    def __str__(self) -> str:
        return f"{self.full_name} ({self.phone_e164})"


class CustomerCredential(models.Model):
    customer = models.OneToOneField(Customer, models.DO_NOTHING, primary_key=True, related_name="credential")
    failed_attempts = models.IntegerField()
    locked_until = models.DateTimeField(null=True)
    last_login_at = models.DateTimeField(null=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "customer_credentials"


class CustomerAddress(models.Model):
    id = models.BigAutoField(primary_key=True)
    customer = models.ForeignKey(Customer, models.DO_NOTHING, related_name="addresses")
    sub_county = models.ForeignKey(SubCounty, models.DO_NOTHING)
    label = models.TextField()
    address_line = models.TextField()
    landmark = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "customer_addresses"

    def __str__(self) -> str:
        return f"{self.address_line}, {self.sub_county.name}" + (f" (near {self.landmark})" if self.landmark else "")


# ----------------------------------------------------------------------------- orders
class Order(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order_number = models.TextField(unique=True)
    customer = models.ForeignKey(Customer, models.DO_NOTHING, related_name="orders")
    fulfillment_branch = models.ForeignKey(Branch, models.DO_NOTHING, verbose_name="branch")
    delivery_address = models.ForeignKey(CustomerAddress, models.DO_NOTHING, null=True)
    delivery_sub_county = models.ForeignKey(SubCounty, models.DO_NOTHING, null=True, verbose_name="delivery area")
    channel = models.CharField(max_length=20, choices=Channel.choices)
    status = models.CharField(max_length=30, choices=OrderStatus.choices)
    subtotal_kes = models.DecimalField("subtotal", max_digits=12, decimal_places=2)
    delivery_fee_kes = models.DecimalField("delivery fee", max_digits=12, decimal_places=2)
    discount_kes = models.DecimalField("discount", max_digits=12, decimal_places=2)
    total_kes = models.GeneratedField(expression=F("subtotal_kes") + F("delivery_fee_kes") - F("discount_kes"),
                                      output_field=models.DecimalField(max_digits=12, decimal_places=2),
                                      db_persist=True, verbose_name="total")
    total_weight_kg = models.DecimalField("weight (kg)", max_digits=10, decimal_places=3)
    fraud_score = models.DecimalField("fraud risk", max_digits=5, decimal_places=4, null=True)
    status_reason = models.TextField("note", null=True, blank=True)
    reservation_expires_at = models.DateTimeField("stock held until", null=True)
    placed_at = models.DateTimeField()
    paid_at = models.DateTimeField(null=True)
    updated_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "orders"
        ordering = ["-placed_at"]
        permissions = [("review_order", "Can approve or reject orders held for fraud review"),
                       ("refund_order", "Can refund paid orders")]

    def __str__(self) -> str:
        return self.order_number

    @property
    def is_delivery(self) -> bool:
        return self.delivery_sub_county_id is not None


class Payment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(Order, models.DO_NOTHING, related_name="payments")
    method = models.TextField()
    status = models.TextField()
    amount_kes = models.DecimalField("amount", max_digits=12, decimal_places=2)
    payer_phone_e164 = models.TextField("payer", null=True)
    mpesa_receipt_number = models.TextField("M-Pesa receipt", null=True)
    result_desc = models.TextField("result", null=True)
    initiated_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "payments"
        ordering = ["initiated_at"]

    def __str__(self) -> str:
        return f"{self.method} {self.status} KES {self.amount_kes:,.0f}"


class Delivery(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(Order, models.DO_NOTHING, related_name="delivery")
    origin_branch = models.ForeignKey(Branch, models.DO_NOTHING)
    destination_sub_county = models.ForeignKey(SubCounty, models.DO_NOTHING, verbose_name="destination")
    distance_km = models.DecimalField(max_digits=8, decimal_places=2)
    vehicle_class = models.TextField("vehicle")
    quoted_fee_kes = models.DecimalField("fee charged", max_digits=10, decimal_places=2)
    actual_cost_kes = models.DecimalField("actual cost", max_digits=10, decimal_places=2, null=True, blank=True)
    dispatched_at = models.DateTimeField(null=True)
    delivered_at = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "deliveries"
        verbose_name_plural = "deliveries"


# ----------------------------------------------------------------------------- plumber requests
class QuoteRequest(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    customer = models.ForeignKey(Customer, models.DO_NOTHING, null=True, blank=True)
    contact_name = models.TextField()
    contact_phone_e164 = models.TextField("phone")
    sub_county = models.ForeignKey(SubCounty, models.DO_NOTHING, verbose_name="area")
    service_type = models.CharField(max_length=30, choices=SERVICE_TYPES)
    description = models.TextField()
    estimated_budget_kes = models.DecimalField("budget (KES)", max_digits=12, decimal_places=2, null=True, blank=True)
    channel = models.CharField(max_length=20, choices=Channel.choices)
    priority = models.CharField("priority (dispatcher)", max_length=10, choices=Priority.choices, null=True, blank=True,
                                help_text="Your call. It also teaches the priority model.")
    predicted_priority = models.CharField("suggested priority", max_length=10, choices=Priority.choices, null=True)
    priority_score = models.DecimalField(max_digits=5, decimal_places=4, null=True)
    status = models.CharField(max_length=20, choices=LeadStatus.choices, default=LeadStatus.NEW)
    created_at = models.DateTimeField()
    first_response_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "quote_requests"
        ordering = ["-created_at"]
        verbose_name = "plumber request"

    def __str__(self) -> str:
        return f"{self.get_service_type_display()} · {self.contact_name}"


# ----------------------------------------------------------------------------- staff (managed by Django)
class FlashSale(models.Model):
    id = models.BigAutoField(primary_key=True)
    product = models.ForeignKey(Product, models.DO_NOTHING, related_name="flash_sales")
    branch = models.ForeignKey(Branch, models.DO_NOTHING, null=True, blank=True,
                               help_text="Leave empty to run the sale at every branch")
    sale_price_kes = models.DecimalField("sale price (KES)", max_digits=12, decimal_places=2)
    starts_at = models.DateTimeField("starts")
    ends_at = models.DateTimeField("ends")
    units_cap = models.PositiveIntegerField("units available", null=True, blank=True,
                                            help_text="How many units sell at the sale price. Empty = no limit.")
    is_active = models.BooleanField("switched on", default=True, help_text="Untick to stop the sale early")
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        managed = False
        db_table = "flash_sales"
        ordering = ["-starts_at"]
        verbose_name = "flash sale"

    def __str__(self) -> str:
        return f"{self.product.sku} flash sale"


class ProductReview(models.Model):
    id = models.BigAutoField(primary_key=True)
    product = models.ForeignKey(Product, models.DO_NOTHING, related_name="reviews")
    customer = models.ForeignKey(Customer, models.DO_NOTHING)
    rating = models.SmallIntegerField()
    title = models.TextField(null=True, blank=True)
    body = models.TextField(null=True, blank=True)
    display_name = models.TextField("shown as")
    is_published = models.BooleanField("published", default=True)
    staff_reply = models.TextField("reply from Marion", null=True, blank=True,
                                   help_text="Shown under the review on the shop. Keep it short and helpful.")
    created_at = models.DateTimeField(editable=False)
    updated_at = models.DateTimeField(editable=False)

    class Meta:
        managed = False
        db_table = "product_reviews"
        ordering = ["-created_at"]
        verbose_name = "review"

    def __str__(self) -> str:
        return f"{self.rating}★ {self.product.sku}"


class StockAlert(models.Model):
    id = models.BigAutoField(primary_key=True)
    product = models.ForeignKey(Product, models.DO_NOTHING)
    branch = models.ForeignKey(Branch, models.DO_NOTHING)
    phone_e164 = models.TextField("phone")
    customer = models.ForeignKey(Customer, models.DO_NOTHING, null=True, blank=True)
    created_at = models.DateTimeField(editable=False)
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "stock_alerts"
        ordering = ["created_at"]
        verbose_name = "back-in-stock request"

    def __str__(self) -> str:
        return f"{self.product.sku} for {self.phone_e164}"


class StaffProfile(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, models.CASCADE, related_name="marion_profile")
    branch = models.ForeignKey(Branch, models.DO_NOTHING, null=True, blank=True, db_constraint=False,
                               help_text="Limit this person to one branch's orders and stock. Empty = all branches.")

    class Meta:
        verbose_name = "branch assignment"

    def __str__(self) -> str:
        return f"{self.user} @ {self.branch or 'all branches'}"
