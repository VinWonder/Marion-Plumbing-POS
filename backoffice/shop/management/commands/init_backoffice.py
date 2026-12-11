"""First-time (and repeatable) setup of the back office.

    python backoffice/manage.py init_backoffice

Creates the `backoffice` schema for Django's own tables, runs migrations, (re)creates the stock view,
creates the staff roles and collects the admin's static files. Safe to run again after updates.
"""
from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.core.management import BaseCommand, call_command
from django.db import connection

ROLES = {
    "Branch staff": {
        "product": ["view"], "brand": ["view"], "category": ["view"], "stocklevel": ["view", "change"],
        "inventorymovement": ["view", "add"], "order": ["view", "change"], "payment": ["view"],
        "customer": ["view"], "quoterequest": ["view", "change"], "branch": ["view"],
        "flashsale": ["view"], "productreview": ["view"], "stockalert": ["view", "change"],
    },
    "Manager": {
        "product": ["view", "add", "change"], "brand": ["view", "add", "change"],
        "category": ["view", "add", "change"], "stocklevel": ["view", "change"], "inventorymovement": ["view", "add"],
        "order": ["view", "change", "review_order", "refund_order"], "payment": ["view"],
        "customer": ["view", "add", "change", "reset_customer_password"], "quoterequest": ["view", "change"],
        "branch": ["view", "add", "change"], "staffprofile": ["view", "add", "change"],
        "user": ["view", "add", "change"],
        "flashsale": ["view", "add", "change", "delete"], "productreview": ["view", "change"],
        "stockalert": ["view", "change"],
    },
}

STOCK_VIEW = """
CREATE OR REPLACE VIEW {bo}.stock_levels AS
SELECT i.branch_id || ':' || i.product_id AS id, i.branch_id, i.product_id,
       i.quantity_on_hand, i.quantity_reserved, i.quantity_on_hand - i.quantity_reserved AS available,
       i.reorder_level,
       CASE WHEN i.quantity_on_hand - i.quantity_reserved <= 0 THEN 'out_of_stock'
            WHEN i.quantity_on_hand - i.quantity_reserved <= i.reorder_level THEN 'low_stock'
            ELSE 'in_stock' END AS state,
       p.is_active AS product_on_sale, i.updated_at
FROM {shop}.inventory i
JOIN {shop}.branches b ON b.id = i.branch_id AND b.is_active
JOIN {shop}.products p ON p.id = i.product_id
"""


class Command(BaseCommand):
    help = "Set up the back office: schema, tables, stock view, staff roles, static files"

    def add_arguments(self, parser):
        parser.add_argument("--skip-static", action="store_true")

    def handle(self, *args, **opts):
        bo, shop = settings.BACKOFFICE_SCHEMA, settings.SHOP_SCHEMA
        with connection.cursor() as cur:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {bo}")
        self.stdout.write(f"schema {bo}: ready")
        call_command("migrate", interactive=False, verbosity=1)
        with connection.cursor() as cur:
            cur.execute(STOCK_VIEW.format(bo=bo, shop=shop))
        self.stdout.write("stock view: ready")

        for role, models in ROLES.items():
            group, _ = Group.objects.get_or_create(name=role)
            perms = []
            for model, actions in models.items():
                for action in actions:
                    codename = action if action in ("review_order", "refund_order", "reset_customer_password") else f"{action}_{model}"
                    perm = Permission.objects.filter(codename=codename).first()
                    if perm is None:
                        self.stderr.write(f"  missing permission {codename}")
                        continue
                    perms.append(perm)
            group.permissions.set(perms)
            self.stdout.write(f"role {role}: {len(perms)} permissions")

        if not opts["skip_static"]:
            call_command("collectstatic", interactive=False, verbosity=0)
            self.stdout.write("static files: collected")
        self.stdout.write(self.style.SUCCESS(
            "Back office ready. Create your own login with: python backoffice/manage.py createsuperuser"))
