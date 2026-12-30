from django.db import migrations


def keep_earlier_referrals(apps, schema_editor):
    """People who joined with a friend's code before it was kept on the account"""
    Referral = apps.get_model("referrals", "Referral")
    ReferralCode = apps.get_model("referrals", "ReferralCode")
    SignupCode = apps.get_model("referrals", "SignupCode")
    codes = dict(ReferralCode.objects.values_list("user_id", "code"))
    SignupCode.objects.bulk_create([
        SignupCode(user_id=referred, friend_id=referrer, code=codes[referrer])
        for referred, referrer in Referral.objects.values_list("referred_id", "referrer_id") if referrer in codes
    ])


class Migration(migrations.Migration):

    dependencies = [
        ('referrals', '0002_marketers'),
    ]

    operations = [
        migrations.RunPython(keep_earlier_referrals, migrations.RunPython.noop),
    ]
