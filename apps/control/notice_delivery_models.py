import uuid

from django.db import models


class DeliveryMode(models.TextChoices):
    LIVE = 'live', '正式'
    SIMULATED = 'simulated', '模拟'
    UNKNOWN = 'unknown', '历史模式未知'


class NoticeRun(models.Model):
    MIXED = 'mixed'

    realm = models.SlugField(max_length=63)
    kind = models.CharField(max_length=12)
    delivery_mode = models.CharField(max_length=12, default=DeliveryMode.LIVE, db_default=DeliveryMode.UNKNOWN)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True)
    failed = models.BooleanField(default=False)
    accepted_count = models.PositiveIntegerField(default=0)
    delivered_count = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    unknown_count = models.PositiveIntegerField(default=0)
    skipped_count = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=('realm', '-started_at'), name='control_notice_run_time_idx')]


class NoticeDelivery(models.Model):
    class Outcome(models.TextChoices):
        PENDING = 'pending', '等待发送结果'
        ACCEPTED = 'accepted', '渠道已受理'
        DELIVERED = 'delivered', '渠道确认已送达'
        FAILED = 'failed', '明确未受理'
        UNKNOWN = 'unknown', '结果未知'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    realm = models.SlugField(max_length=63)
    kind = models.CharField(max_length=12)
    channel = models.CharField(max_length=32)
    delivery_mode = models.CharField(
        max_length=12, choices=DeliveryMode.choices, default=DeliveryMode.LIVE, db_default=DeliveryMode.UNKNOWN,
    )
    subject_digest = models.CharField(max_length=64, blank=True)
    recipient_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField(null=True)
    reminder_day = models.PositiveSmallIntegerField(null=True)
    expired = models.BooleanField(default=False)
    priority = models.BooleanField(default=False)
    outcome = models.CharField(max_length=12, choices=Outcome.choices, default=Outcome.PENDING)
    code = models.CharField(max_length=32, blank=True)
    attempts = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_attempt_at = models.DateTimeField()
    run = models.ForeignKey(NoticeRun, on_delete=models.SET_NULL, null=True, related_name='deliveries')

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('realm', 'subject_digest', 'channel', 'expires_at', 'reminder_day', 'expired', 'delivery_mode'),
                condition=models.Q(kind='expiry'),
                name='control_notice_expiry_uniq',
            ),
            models.UniqueConstraint(
                fields=('realm', 'subject_digest', 'expires_at', 'reminder_day', 'expired', 'delivery_mode'),
                condition=models.Q(kind='expiry', priority=True) & ~models.Q(outcome='failed'),
                name='control_notice_priority_uniq',
            ),
        ]
        indexes = [models.Index(fields=('realm', '-created_at'), name='control_notice_realm_time_idx')]
