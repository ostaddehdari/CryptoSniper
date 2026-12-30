"""Permit inserts into installations retaining the retired trailing trigger column.

Current trade plans use trailing_trigger. Older databases can carry an unrelated
percentage_trigger column outside Django's migration state. Preserve all values
and relax only that obsolete column's NOT NULL constraint; do not invent a value.
"""

from django.db import migrations


def repair_legacy_trigger(apps, schema_editor):
    model = apps.get_model("tradeplans", "TradePlan")
    table = model._meta.db_table
    retired_column = "percentage_trigger"
    if retired_column in {field.column for field in model._meta.local_concrete_fields}:
        raise RuntimeError("percentage_trigger is no longer a retired column")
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
    dependencies = [("tradeplans", "0005_tradeplan_tp4_alter_tradeplan_trailing_trigger")]

    # Reversing the Django migration must not reinstate the obsolete constraint.
    operations = [migrations.RunPython(repair_legacy_trigger, migrations.RunPython.noop)]
