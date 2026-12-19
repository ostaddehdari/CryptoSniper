from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("operations", "0005_external_policy_feed")]

    operations = [
        migrations.AlterField(
            model_name="externaltradepolicy",
            name="state",
            field=models.CharField(
                choices=[
                    ("active", "فعال"),
                    ("exit_submitted", "خروج ارسال شده"),
                    ("closed", "خروج اجرا شده"),
                    ("disabled", "غیرفعال"),
                    ("error", "خطا"),
                ],
                default="active",
                max_length=20,
            ),
        ),
    ]
