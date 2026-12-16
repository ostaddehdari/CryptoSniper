from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("operations", "0004_external_policy_tp4")]

    operations = [
        migrations.AddField(
            model_name="externaltradepolicy",
            name="last_feed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
