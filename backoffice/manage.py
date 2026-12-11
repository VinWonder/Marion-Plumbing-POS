#!/usr/bin/env python
"""Marion back office (Django admin over the shop database).

    python backoffice/manage.py init_backoffice      # first run: schema, tables, roles, static files
    python backoffice/manage.py createsuperuser      # your own login
    python backoffice/manage.py runserver 8001       # optional: run on its own (normally served by the API at /backoffice/)
"""
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "backoffice_site.settings")
    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)
