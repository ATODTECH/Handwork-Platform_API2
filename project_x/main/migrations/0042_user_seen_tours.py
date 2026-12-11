# Remember finished or skipped dashboard walkthroughs on the account instead of only in one browser

from django.db import migrations, models


def mark_existing_accounts(apps, schema_editor):
    """Accounts that already use the dashboard shouldn't get the welcome tour now.
    Artisans still under review haven't seen theirs (it starts once they're approved), so they keep it."""
    User = apps.get_model("main", "User")
    User.objects.filter(role="USER").update(seen_tours=["customer"])
    User.objects.filter(role="ARTISAN", verification_status="APPROVED").update(seen_tours=["artisan"])


class Migration(migrations.Migration):

    dependencies = [
        ('main', '0041_user_document_any_file'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='seen_tours',
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.RunPython(mark_existing_accounts, migrations.RunPython.noop),
    ]
