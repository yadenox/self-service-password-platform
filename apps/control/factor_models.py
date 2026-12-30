import uuid

from django.db import models


__all__ = ['TotpEnrollment', 'TotpRecoveryCode']


class TotpEnrollment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    realm = models.CharField(max_length=63)
    stable_id = models.CharField(max_length=255)
    encrypted_secret = models.TextField()
    last_time_step = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['realm', 'stable_id'], name='control_totp_identity_unique'),
        ]


class TotpRecoveryCode(models.Model):
    realm = models.CharField(max_length=63)
    stable_id = models.CharField(max_length=255)
    code_digest = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['realm', 'stable_id'], name='control_recovery_identity_uniq'),
        ]
        indexes = [models.Index(fields=['realm', 'expires_at'], name='control_recovery_exp_idx')]
