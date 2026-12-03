"""Repair the second required legacy error column on managed installations.

The current account model does not write this retired column. Older production
tables may retain it as NOT NULL without a database default, rejecting every
account INSERT even after the last_error_code compatibility migration.
"""

from django.db import migrations


def repair_legacy_message_default(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        columns = {
            column.name
            for column in connection.introspection.get_table_description(
                cursor, "exchanges_userexchangeaccount"
            )
        }
        if "last_error_message" in columns:
            cursor.execute(
                "ALTER TABLE exchanges_userexchangeaccount "
                "ALTER COLUMN last_error_message SET DEFAULT ''"
            )


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0008_legacy_account_error_default")]

    operations = [migrations.RunPython(repair_legacy_message_default, migrations.RunPython.noop)]
