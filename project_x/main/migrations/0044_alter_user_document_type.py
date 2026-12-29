from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('main', '0043_account_sides'),
    ]

    operations = [
        migrations.AlterField(
            model_name='user',
            name='document_type',
            field=models.CharField(blank=True, choices=[('DL', "Driver's License"), ('PSP', 'Passport'), ('NIN', 'NIN Slip/Card'), ('VC', "Voter's Card")], max_length=16, null=True),
        ),
    ]
