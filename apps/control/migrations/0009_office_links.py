from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):
    dependencies = [('control', '0008_console_mfa')]

    operations = [
        migrations.CreateModel(
            name='OfficeIdentityLink',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('realm', models.CharField(max_length=63)),
                ('provider', models.CharField(max_length=6)),
                ('scope_key', models.CharField(editable=False, max_length=64)),
                ('identity_key', models.CharField(editable=False, max_length=64)),
                ('member_key', models.CharField(editable=False, max_length=64)),
                ('encrypted_member', models.TextField(editable=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('last_verified_at', models.DateTimeField(default=timezone.now)),
                ('conflicted_at', models.DateTimeField(null=True)),
                ('revoked_at', models.DateTimeField(null=True)),
            ],
            options={
                'constraints': [
                    models.UniqueConstraint(fields=('scope_key', 'identity_key', 'member_key'), name='control_office_scope_pair'),
                    models.UniqueConstraint(
                        condition=models.Q(conflicted_at__isnull=True, revoked_at__isnull=True),
                        fields=('scope_key', 'identity_key'), name='control_office_scope_subject',
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(conflicted_at__isnull=True, revoked_at__isnull=True),
                        fields=('scope_key', 'member_key'), name='control_office_scope_member',
                    ),
                ],
                'indexes': [models.Index(fields=['realm', 'created_at'], name='control_office_realm_time')],
            },
        ),
    ]
