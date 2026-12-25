import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0014_livespotorder_filled_quote_and_more")]

    operations = [
        migrations.CreateModel(
            name="AccountMarketFee",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("source", models.CharField(max_length=32)),
                ("maker_fee", models.DecimalField(decimal_places=12, max_digits=18)),
                ("taker_fee", models.DecimalField(decimal_places=12, max_digits=18)),
                ("credential_fingerprint", models.CharField(editable=False, max_length=64)),
                ("observed_at", models.DateTimeField()),
                (
                    "account",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="market_fee_snapshots",
                        to="exchanges.userexchangeaccount",
                    ),
                ),
                (
                    "market",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="account_fee_snapshots",
                        to="exchanges.exchangemarket",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("account", "market", "source"),
                        name="account_market_fee_source_unique",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("maker_fee__gte", 0),
                            ("maker_fee__lt", 1),
                            ("taker_fee__gt", 0),
                            ("taker_fee__lt", 1),
                        ),
                        name="account_market_fee_valid_rates",
                    ),
                ],
            },
        ),
        migrations.AddField(
            model_name="livespotorder",
            name="approved_fee_rate",
            field=models.DecimalField(blank=True, decimal_places=12, max_digits=18, null=True),
        ),
        migrations.AddField(
            model_name="livespotorder",
            name="approved_fee_source",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
    ]
