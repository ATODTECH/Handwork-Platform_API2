from django.core.management.base import BaseCommand
from django.db import transaction

from services.catalog_sync import apply_catalog
from services.models.services_models import Category, Services


class Command(BaseCommand):
    help = ("Create the catalogue's categories and services and rename old ones. Safe to run repeatedly: "
            "existing rows keep their descriptions.")

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would change without saving.")

    @transaction.atomic
    def handle(self, *args, dry_run=False, **options):
        counts = apply_catalog(Category, Services, log=self.stdout.write)
        summary = (f"{counts['categories']} categories, {counts['services']} services created; "
                   f"{counts['renamed']} renamed; {counts['links']} links added")
        if dry_run:
            transaction.set_rollback(True)
            self.stdout.write(self.style.WARNING(f"Dry run, nothing saved: {summary}"))
        else:
            self.stdout.write(self.style.SUCCESS(summary))
