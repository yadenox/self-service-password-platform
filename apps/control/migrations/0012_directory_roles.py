import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('control', '0011_admin_passkey'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(
            name='DirectoryConsolePrincipal',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('realm', models.CharField(max_length=63)),
                ('stable_id', models.CharField(max_length=255)),
                ('username', models.CharField(max_length=255)),
                ('user', models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE, related_name='directory_console_principal',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'constraints': [models.UniqueConstraint(fields=('realm', 'stable_id'), name='control_directory_principal')],
            },
        ),
        migrations.CreateModel(
            name='DirectoryRoleGrant',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('realm', models.CharField(max_length=63)),
                ('subject_type', models.CharField(choices=[('user', 'User'), ('group', 'Group')], max_length=5)),
                ('stable_id', models.CharField(max_length=255)),
                ('name', models.CharField(max_length=255)),
                ('dn', models.CharField(blank=True, max_length=2048)),
                ('role', models.CharField(max_length=10)),
                ('revision', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'constraints': [models.UniqueConstraint(
                    fields=('realm', 'subject_type', 'stable_id', 'role'), name='control_directory_role_grant',
                )],
            },
        ),
    ]
