"""Allow a revoked account label to be reused without deleting historical trades."""

from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0009_legacy_account_error_message_default")]

    operations = [
        migrations.RemoveConstraint(
            model_name="userexchangeaccount", name="user_exchange_account_label_unique"
        ),
        migrations.AddConstraint(
            model_name="userexchangeaccount",
            constraint=models.UniqueConstraint(
                fields=("owner", "exchange", "label"),
                condition=~Q(credentials_encrypted=""),
                name="user_exchange_account_label_unique",
            ),
        ),
    ]
