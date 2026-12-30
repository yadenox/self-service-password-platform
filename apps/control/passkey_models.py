import uuid

from django.db import models


__all__ = ['PasskeyCredential', 'PasskeyChallenge']


class PasskeyCredential(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    realm = models.CharField(max_length=63)
    stable_id = models.CharField(max_length=255)
    rp_id = models.CharField(max_length=253)
    credential_id = models.BinaryField(max_length=1023)
    public_key = models.BinaryField()
    user_handle = models.BinaryField(max_length=32)
    sign_count = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['rp_id', 'credential_id'], name='control_passkey_rp_cred_uniq'),
        ]
        indexes = [models.Index(fields=['realm', 'stable_id', 'rp_id'], name='control_passkey_owner_idx')]


class PasskeyChallenge(models.Model):
    id = models.CharField(max_length=64, primary_key=True)
    challenge = models.BinaryField(max_length=32)
    expires_at = models.DateTimeField(db_index=True)
