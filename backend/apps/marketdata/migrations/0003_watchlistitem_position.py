from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("marketdata", "0002_historicalcandle")]

    operations = [
        migrations.AddField(
            model_name="watchlistitem",
            name="position",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AlterModelOptions(
            name="watchlistitem",
            options={"ordering": ("position", "created_at", "pk")},
        ),
    ]
