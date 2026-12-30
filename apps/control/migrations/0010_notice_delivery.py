import uuid

from django.db import migrations, models
from django.db.models import deletion


class Migration(migrations.Migration):
    dependencies = [('control', '0009_office_links')]

    operations = [
        migrations.CreateModel(
            name='NoticeRun',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('realm', models.SlugField(max_length=63)),
                ('kind', models.CharField(max_length=12)),
                ('started_at', models.DateTimeField(auto_now_add=True)),
                ('finished_at', models.DateTimeField(null=True)),
                ('failed', models.BooleanField(default=False)),
                ('accepted_count', models.PositiveIntegerField(default=0)),
                ('delivered_count', models.PositiveIntegerField(default=0)),
                ('failed_count', models.PositiveIntegerField(default=0)),
                ('unknown_count', models.PositiveIntegerField(default=0)),
                ('skipped_count', models.PositiveIntegerField(default=0)),
            ],
            options={'indexes': [models.Index(fields=['realm', '-started_at'], name='control_notice_run_time_idx')]},
        ),
        migrations.CreateModel(
            name='NoticeDelivery',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('realm', models.SlugField(max_length=63)),
                ('kind', models.CharField(max_length=12)),
                ('channel', models.CharField(max_length=12)),
                ('subject_digest', models.CharField(blank=True, max_length=64)),
                ('recipient_digest', models.CharField(max_length=64)),
                ('expires_at', models.DateTimeField(null=True)),
                ('reminder_day', models.PositiveSmallIntegerField(null=True)),
                ('expired', models.BooleanField(default=False)),
                ('priority', models.BooleanField(default=False)),
                ('outcome', models.CharField(
                    choices=[('pending', '等待发送结果'), ('accepted', '渠道已受理'),
                             ('delivered', '渠道确认已送达'), ('failed', '明确未受理'), ('unknown', '结果未知')],
                    default='pending', max_length=12,
                )),
                ('code', models.CharField(blank=True, max_length=32)),
                ('attempts', models.PositiveIntegerField(default=1)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('last_attempt_at', models.DateTimeField()),
                ('run', models.ForeignKey(
                    null=True, on_delete=deletion.SET_NULL, related_name='deliveries', to='control.noticerun',
                )),
            ],
            options={
                'indexes': [models.Index(fields=['realm', '-created_at'], name='control_notice_realm_time_idx')],
                'constraints': [
                    models.UniqueConstraint(
                        condition=models.Q(kind='expiry'),
                        fields=('realm', 'subject_digest', 'channel', 'expires_at', 'reminder_day', 'expired'),
                        name='control_notice_expiry_uniq',
                    ),
                    models.UniqueConstraint(
                        condition=models.Q(kind='expiry', priority=True) & ~models.Q(outcome='failed'),
                        fields=('realm', 'subject_digest', 'expires_at', 'reminder_day', 'expired'),
                        name='control_notice_priority_uniq',
                    ),
                ],
            },
        ),
    ]
