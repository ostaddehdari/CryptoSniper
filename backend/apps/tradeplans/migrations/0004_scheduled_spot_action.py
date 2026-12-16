import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [
        ("tradeplans", "0003_stage23_trailing_trigger"),
        ("exchanges", "0011_live_spot_close_source"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ScheduledSpotAction",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("due_at", models.DateTimeField()),
                (
                    "min_sell_price",
                    models.DecimalField(blank=True, decimal_places=16, max_digits=32, null=True),
                ),
                (
                    "state",
                    models.CharField(
                        choices=[
                            ("pending", "در انتظار"),
                            ("queued", "در صف سفارش"),
                            ("skipped", "اجرا نشد"),
                            ("cancelled", "لغوشده"),
                        ],
                        default="pending",
                        max_length=12,
                    ),
                ),
                ("error_code", models.CharField(blank=True, max_length=50)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "owner",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL
                    ),
                ),
                (
                    "plan",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="tradeplans.tradeplan",
                    ),
                ),
                (
                    "close_source",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="exchanges.livespotorder",
                    ),
                ),
                (
                    "order",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="scheduled_actions",
                        to="exchanges.livespotorder",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="scheduledspotaction",
            constraint=models.CheckConstraint(
                condition=(
                    Q(plan__isnull=False, close_source__isnull=True)
                    | Q(plan__isnull=True, close_source__isnull=False)
                ),
                name="scheduled_spot_exactly_one_target",
            ),
        ),
        migrations.AddConstraint(
            model_name="scheduledspotaction",
            constraint=models.UniqueConstraint(
                condition=Q(state="pending"), fields=("plan",), name="scheduled_open_one_pending"
            ),
        ),
        migrations.AddConstraint(
            model_name="scheduledspotaction",
            constraint=models.UniqueConstraint(
                condition=Q(state="pending"),
                fields=("close_source",),
                name="scheduled_close_one_pending",
            ),
        ),
    ]
