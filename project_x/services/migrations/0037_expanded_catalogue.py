"""
Moves an existing catalogue to the expanded one in services/catalog.py: renames the old categories and services
(keeping their ids, so artisans, requests and bookings carry over), adds the new ones, links each service to the
categories that list it, gives artisans the services split out of ones they offered, and moves requests whose
category no longer holds their service. A database with no categories yet (a fresh one) is left for seed_catalog.
"""
from django.db import migrations

from services.catalog_sync import apply_catalog, tidy_after_expansion


def expand(apps, schema_editor):
    Category = apps.get_model("services", "Category")
    if not Category.objects.exists():
        return
    Services = apps.get_model("services", "Services")
    apply_catalog(Category, Services, log=print)
    tidy_after_expansion(Category, Services, apps.get_model("main", "Skill"), apps.get_model("services", "JobRequest"),
                         log=print)


class Migration(migrations.Migration):

    dependencies = [
        ("services", "0036_unlisted_services"),
        ("main", "0040_support_notifications"),
    ]

    operations = [
        migrations.RunPython(expand, migrations.RunPython.noop),
    ]
