import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0010_released_revoked_account_label")]

    operations = [
        migrations.AddField(
            model_name="livespotorder",
            name="close_source",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="manual_close_orders",
                to="exchanges.livespotorder",
            ),
        ),
        migrations.AddField(
            model_name="livespotorder",
            name="scheduled_due_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="livespotorder",
            constraint=models.UniqueConstraint(
                condition=Q(
                    state__in=(
                        "pending",
                        "submitting",
                        "open",
                        "partial",
                        "uncertain",
                        "filled",
                        "cancelled",
                    )
                ),
                fields=("close_source",),
                name="live_spot_one_nonfailed_close",
            ),
        ),
    ]
