# ID documents can be a photo or a document (PDF, Word, ODT, RTF); the serializer checks the type

from django.db import migrations, models
import main.storage


class Migration(migrations.Migration):

    dependencies = [
        ('main', '0040_support_notifications'),
    ]

    operations = [
        migrations.AlterField(
            model_name='user',
            name='document',
            field=models.FileField(blank=True, null=True, storage=main.storage.private_media_storage, upload_to='onboarding_docs/', verbose_name='onboarding_docs'),
        ),
    ]
