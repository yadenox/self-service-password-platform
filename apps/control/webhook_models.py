from django.db import models
from django.utils import timezone


class WebhookDelivery(models.Model):
    class State(models.TextChoices):
        PENDING = 'pending'
        DELIVERED = 'delivered'
        FAILED = 'failed'
        DISCARDED = 'discarded'

    realm = models.SlugField(max_length=63)
    subscription = models.SlugField(max_length=63)
    endpoint_hash = models.CharField(max_length=64)
    event_id = models.UUIDField()
    event_type = models.CharField(max_length=64)
    occurred_at = models.DateTimeField()
    state = models.CharField(max_length=12, choices=State.choices, default=State.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('realm', 'subscription', 'event_id'), name='control_webhook_realm_event_uniq',
            ),
        ]
        indexes = [
            models.Index(fields=('realm', 'state', 'next_attempt_at'), name='control_webhook_ready_idx'),
        ]
