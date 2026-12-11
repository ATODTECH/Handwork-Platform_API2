# Requests can carry documents (plans, quotes) as well as photos and videos

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('services', '0039_advance_acknowledgement'),
    ]

    operations = [
        migrations.AlterField(
            model_name='requestattachment',
            name='kind',
            field=models.CharField(choices=[('IMAGE', 'Image'), ('VIDEO', 'Video'), ('DOCUMENT', 'Document')], max_length=8),
        ),
    ]
