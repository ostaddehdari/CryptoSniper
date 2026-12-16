import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0010_released_revoked_account_label")]

    operations = [
        migrations.AddField(
            model_name="livespotorder",
            name="close_source",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="manual_close_order",
                to="exchanges.livespotorder",
            ),
        ),
        migrations.AddField(
            model_name="livespotorder",
            name="scheduled_due_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
