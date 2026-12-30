import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('control', '0007_managed_configuration'),
    ]

    operations = [
        migrations.CreateModel(
            name='ConsoleMFA',
            fields=[
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                                              serialize=False, to=settings.AUTH_USER_MODEL)),
                ('factor_epoch', models.UUIDField(default=uuid.uuid4, editable=False)),
                ('session_epoch', models.UUIDField(default=uuid.uuid4, editable=False)),
                ('encrypted_secret', models.TextField(blank=True, default='', editable=False)),
                ('last_time_step', models.BigIntegerField(default=-1)),
                ('recovery_digests', models.JSONField(default=list, editable=False)),
                ('activation_digest', models.CharField(blank=True, default='', editable=False, max_length=64)),
                ('activation_expires_at', models.DateTimeField(editable=False, null=True)),
            ],
        ),
    ]
