from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class ApprovalRequest(models.Model):
    class Operation(models.TextChoices):
        RESET = 'reset', '重置密码'
        UNLOCK = 'unlock', '解锁账号'

    class Status(models.TextChoices):
        PENDING = 'pending', '待审批'
        APPROVED = 'approved', '已批准'
        DENIED = 'denied', '已拒绝'
        REVOKED = 'revoked', '已撤销'
        CONSUMED = 'consumed', '已使用'
        EXPIRED = 'expired', '已过期'

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    realm = models.CharField(max_length=64)
    requester = models.CharField(max_length=256)
    stable_id = models.CharField(max_length=255)
    operation = models.CharField(max_length=12, choices=Operation.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True)
    consumed_at = models.DateTimeField(null=True)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name='reviewed_approvals',
    )

    class Meta:
        ordering = ('-created_at', '-id')
        indexes = [models.Index(fields=('realm', 'stable_id', 'operation', '-created_at'), name='approval_scope_recent_idx')]
        constraints = [
            models.UniqueConstraint(
                fields=('realm', 'stable_id', 'operation'),
                condition=Q(status__in=('pending', 'approved')),
                name='approval_active_scope_unique',
            ),
        ]

    @property
    def current_status(self):
        if self.status in (self.Status.PENDING, self.Status.APPROVED) and self.expires_at <= timezone.now():
            return self.Status.EXPIRED
        return self.status
