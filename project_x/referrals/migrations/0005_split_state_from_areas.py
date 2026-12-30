from django.db import migrations

STATES = {
    "Abia", "Abuja", "Adamawa", "Akwa Ibom", "Anambra", "Bauchi", "Bayelsa", "Benue", "Borno", "Cross River", "Delta",
    "Ebonyi", "Edo", "Ekiti", "Enugu", "Gombe", "Imo", "Jigawa", "Kaduna", "Kano", "Katsina", "Kebbi", "Kogi", "Kwara",
    "Lagos", "Nasarawa", "Niger", "Ogun", "Ondo", "Osun", "Oyo", "Plateau", "Rivers", "Sokoto", "Taraba", "Yobe", "Zamfara",
}


def split_state_from_areas(apps, schema_editor):
    """For a short while areas were saved as "Yaba, Lagos". When they all name one state, it becomes the marketer's
    state and the areas keep just their names. Areas in two states, or with none, are left for an admin to edit."""
    Marketer = apps.get_model("referrals", "Marketer")
    for marketer in Marketer.objects.filter(state=""):
        parts = [area.rpartition(", ") for area in marketer.areas]
        states = {state for _, _, state in parts}
        if len(states) == 1 and states <= STATES and all(name for name, _, _ in parts):
            marketer.state = states.pop()
            marketer.areas = [name for name, _, _ in parts]
            marketer.save(update_fields=["state", "areas"])


class Migration(migrations.Migration):

    dependencies = [
        ('referrals', '0004_marketer_state'),
    ]

    operations = [
        migrations.RunPython(split_state_from_areas, migrations.RunPython.noop),
    ]
