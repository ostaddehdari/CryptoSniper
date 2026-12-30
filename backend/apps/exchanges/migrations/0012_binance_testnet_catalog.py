from django.db import migrations


def enable_binance_testnet(apps, schema_editor):
    apps.get_model("exchanges", "Exchange").objects.filter(adapter_code="binance").update(
        sandbox_supported=True
    )


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0011_live_spot_close_source")]
    operations = [migrations.RunPython(enable_binance_testnet, migrations.RunPython.noop)]
