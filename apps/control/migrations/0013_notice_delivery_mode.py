from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('control', '0012_directory_roles')]

    operations = [
        migrations.AddField(
            model_name='noticerun', name='delivery_mode',
            field=models.CharField(default='live', db_default='unknown', max_length=12),
        ),
        migrations.AddField(
            model_name='noticedelivery', name='delivery_mode',
            field=models.CharField(
                choices=[('live', '正式'), ('simulated', '模拟'), ('unknown', '历史模式未知')],
                default='live', db_default='unknown', max_length=12,
            ),
        ),
        migrations.AlterField(
            model_name='noticedelivery', name='channel', field=models.CharField(max_length=32),
        ),
        migrations.RemoveConstraint(model_name='noticedelivery', name='control_notice_expiry_uniq'),
        migrations.RemoveConstraint(model_name='noticedelivery', name='control_notice_priority_uniq'),
        migrations.AddConstraint(
            model_name='noticedelivery',
            constraint=models.UniqueConstraint(
                fields=('realm', 'subject_digest', 'channel', 'expires_at', 'reminder_day', 'expired', 'delivery_mode'),
                condition=models.Q(kind='expiry'), name='control_notice_expiry_uniq',
            ),
        ),
        migrations.AddConstraint(
            model_name='noticedelivery',
            constraint=models.UniqueConstraint(
                fields=('realm', 'subject_digest', 'expires_at', 'reminder_day', 'expired', 'delivery_mode'),
                condition=models.Q(kind='expiry', priority=True) & ~models.Q(outcome='failed'),
                name='control_notice_priority_uniq',
            ),
        ),
    ]
