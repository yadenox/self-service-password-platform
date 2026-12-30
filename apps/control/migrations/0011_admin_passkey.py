import uuid

from django.conf import settings
from django.db import migrations, models
from django.db.models import deletion


class Migration(migrations.Migration):
    dependencies = [
        ('control', '0010_notice_delivery'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AdminPasskeyChallenge',
            fields=[
                ('id', models.CharField(max_length=64, primary_key=True, serialize=False)),
                ('challenge', models.BinaryField(max_length=32)),
                ('expires_at', models.DateTimeField(db_index=True)),
            ],
        ),
        migrations.CreateModel(
            name='AdminPasskeyCredential',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('enrollment_id', models.UUIDField()),
                ('rp_id', models.CharField(max_length=253)),
                ('credential_id', models.BinaryField(max_length=1023)),
                ('public_key', models.BinaryField()),
                ('user_handle', models.BinaryField(max_length=32)),
                ('sign_count', models.PositiveBigIntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('last_used_at', models.DateTimeField(null=True)),
                ('user', models.ForeignKey(on_delete=deletion.CASCADE, related_name='console_passkeys', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('rp_id', 'credential_id'), name='control_admin_passkey_rp_uniq')],
            },
        ),
    ]
