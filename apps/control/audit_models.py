from django.db import models
from django.utils import timezone


class AuditEvent(models.Model):
    event_id = models.UUIDField(primary_key=True, editable=False)
    realm = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now, db_index=True, editable=False)
    kind = models.CharField(max_length=64)
    actor_id = models.CharField(max_length=64, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    data = models.JSONField(default=dict)

    class Meta:
        ordering = ("-created_at", "-event_id")
        indexes = [
            models.Index(fields=("realm", "-created_at", "-event_id"), name="audit_realm_time_idx"),
            models.Index(fields=("realm", "kind", "-created_at"), name="audit_realm_kind_idx"),
        ]
