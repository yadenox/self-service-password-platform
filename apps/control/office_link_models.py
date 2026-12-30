from django.db import models
from django.db.models import Q
from django.utils import timezone


class OfficeIdentityLink(models.Model):
    realm = models.CharField(max_length=63)
    provider = models.CharField(max_length=6)
    scope_key = models.CharField(max_length=64, editable=False)
    identity_key = models.CharField(max_length=64, editable=False)
    member_key = models.CharField(max_length=64, editable=False)
    encrypted_member = models.TextField(editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    last_verified_at = models.DateTimeField(default=timezone.now)
    conflicted_at = models.DateTimeField(null=True)
    revoked_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=('scope_key', 'identity_key', 'member_key'), name='control_office_scope_pair'),
            models.UniqueConstraint(
                fields=('scope_key', 'identity_key'), condition=Q(conflicted_at__isnull=True, revoked_at__isnull=True),
                name='control_office_scope_subject',
            ),
            models.UniqueConstraint(
                fields=('scope_key', 'member_key'), condition=Q(conflicted_at__isnull=True, revoked_at__isnull=True),
                name='control_office_scope_member',
            ),
        ]
        indexes = [models.Index(fields=('realm', 'created_at'), name='control_office_realm_time')]
