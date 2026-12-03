"""Allow account creation on older installations with an extra required error column.

That column is absent from the current Django model and initial migration, but
some deployed databases retain it with NOT NULL and no database default. Django
does not include unknown columns in INSERT; a database default is therefore
required until the legacy column can be retired in a separate audited cleanup.
"""

from django.db import migrations


def repair_legacy_default(apps, schema_editor):
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        columns = {
            column.name
            for column in connection.introspection.get_table_description(
                cursor, "exchanges_userexchangeaccount"
            )
        }
        if "last_error_code" in columns:
            cursor.execute(
                "ALTER TABLE exchanges_userexchangeaccount "
                "ALTER COLUMN last_error_code SET DEFAULT ''"
            )


class Migration(migrations.Migration):
    dependencies = [("exchanges", "0007_stage24_liveorder_archived_at")]

    operations = [migrations.RunPython(repair_legacy_default, migrations.RunPython.noop)]
