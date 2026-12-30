from django.db import migrations, models
from django.utils import timezone


def mark_completed_deliveries(apps, schema_editor):
    deliveries = apps.get_model("control", "WebhookDelivery").objects.using(schema_editor.connection.alias)
    deliveries.filter(
        state__in=("delivered", "failed", "discarded"), finished_at__isnull=True,
    ).update(finished_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [("control", "0001_initial")]

    operations = [
        migrations.AddField(
            model_name="webhookdelivery",
            name="finished_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.RunPython(mark_completed_deliveries, migrations.RunPython.noop),
    ]
