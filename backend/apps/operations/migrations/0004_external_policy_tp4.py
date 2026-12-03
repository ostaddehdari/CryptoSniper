from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("operations", "0003_stage24_external_archived_at")]

    operations = [
        migrations.AddField(
            model_name="externaltradepolicy",
            name="tp4",
            field=models.DecimalField(blank=True, decimal_places=16, max_digits=32, null=True),
        ),
        migrations.RemoveConstraint(
            model_name="externaltradepolicy", name="external_policy_trigger_range"
        ),
        migrations.AddConstraint(
            model_name="externaltradepolicy",
            constraint=models.CheckConstraint(
                condition=Q(trailing_trigger__gte=1) & Q(trailing_trigger__lte=4),
                name="external_policy_trigger_range",
            ),
        ),
    ]
