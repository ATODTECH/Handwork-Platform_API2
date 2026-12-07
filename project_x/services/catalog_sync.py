"""
Brings the database's categories and services in line with `services/catalog.py`.

`apply_catalog` takes the model classes so a migration can pass its historical models. It is safe to run again: rows
are matched without regard to case, and existing descriptions are left alone (staff may have edited them).
"""
from collections import Counter

from services.catalog import CATALOG, RENAMED_CATEGORIES, RENAMED_SERVICES, SPLIT_SERVICES


def find(model, name):
    return model.objects.filter(name__iexact=name).first()


def rename(model, renames, counts, log):
    for old, new in renames.items():
        row = find(model, old)
        if row is None or row.name == new:
            continue
        clash = find(model, new)
        if clash is not None and clash.pk != row.pk:
            # Both exist already (e.g. staff added the new name by hand): leave them for staff to merge
            log(f"! {model.__name__} {old!r} not renamed: {new!r} already exists")
            continue
        log(f"~ {model.__name__} {row.name} -> {new}")
        row.name = new
        row.save(update_fields=["name"])
        counts["renamed"] += 1


def apply_catalog(Category, Services, log=lambda line: None):
    """Rename old rows, then create missing categories and services and link them. Returns counts."""
    counts = Counter()
    rename(Category, RENAMED_CATEGORIES, counts, log)
    rename(Services, RENAMED_SERVICES, counts, log)

    for entry in CATALOG:
        category = find(Category, entry["name"])
        if category is None:
            category = Category.objects.create(name=entry["name"], description=entry["description"])
            counts["categories"] += 1
            log(f"+ category {category.name}")
        linked = set(category.service.values_list("pk", flat=True))
        for name, description in entry["services"]:
            service = find(Services, name)
            if service is None:
                service = Services.objects.create(name=name, description=description)
                counts["services"] += 1
                log(f"  + service {name}")
            if service.pk not in linked:
                category.service.add(service)
                linked.add(service.pk)
                counts["links"] += 1
    return counts


def tidy_after_expansion(Category, Services, Skill, JobRequest, log=lambda line: None):
    """
    One-off steps for the move to the expanded catalogue (run once, by the migration; not by seed_catalog, since
    they would undo staff changes made later):
    - a catalogue service is only linked to the categories that list it (e.g. Barbing leaves Fashion for Beauty);
      services staff added themselves keep their links;
    - artisans who offered a service that was split also get the new ones;
    - a request whose category no longer holds any of its services moves to its first service's category.
    """
    counts = Counter()
    homes = {}
    for entry in CATALOG:
        for name, _ in entry["services"]:
            homes.setdefault(name.lower(), set()).add(entry["name"].lower())

    for category in Category.objects.all():
        for service in category.service.all():
            allowed = homes.get(service.name.lower())
            if allowed is not None and category.name.lower() not in allowed:
                category.service.remove(service)
                counts["unlinked"] += 1
                log(f"- {service.name} no longer in {category.name}")

    for source, extras in SPLIT_SERVICES.items():
        old = find(Services, source)
        new = [service for service in (find(Services, name) for name in extras) if service is not None]
        if old is None or not new:
            continue
        for skill in Skill.objects.filter(services=old):
            skill.services.add(*new)
            counts["artisans"] += 1

    for job_request in JobRequest.objects.filter(category__isnull=False).prefetch_related("services"):
        services = list(job_request.services.all())
        if not services:
            continue
        held = set(job_request.category.service.values_list("pk", flat=True))
        if any(service.pk in held for service in services):
            continue
        home = Category.objects.filter(service=services[0]).order_by("pk").first()
        if home is not None:
            job_request.category = home
            job_request.save(update_fields=["category"])
            counts["requests"] += 1
    return counts
