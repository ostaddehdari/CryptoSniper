"""Preserve the retired order_type column left by historical releases.

The current order type is stored in the immutable trade-plan preview snapshot.
Old rows must retain their original values, but current inserts omit this column.
"""

from django.db import migrations


def repair_legacy_order_type(apps, schema_editor):
    model = apps.get_model("tradeplans", "TradePlan")
    table = model._meta.db_table
    retired_column = "order_type"
    if retired_column in {field.column for field in model._meta.local_concrete_fields}:
        raise RuntimeError("order_type is no longer a retired column")
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        columns = {
            column.name: column
            for column in connection.introspection.get_table_description(cursor, table)
        }
        column = columns.get(retired_column)
        if column is not None and not column.null_ok:
            cursor.execute(
                f"ALTER TABLE {schema_editor.quote_name(table)} "
                f"ALTER COLUMN {schema_editor.quote_name(retired_column)} DROP NOT NULL"
            )


class Migration(migrations.Migration):
    dependencies = [("tradeplans", "0006_legacy_percentage_trigger")]

    operations = [migrations.RunPython(repair_legacy_order_type, migrations.RunPython.noop)]
