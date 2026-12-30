from uuid import uuid4

from django.db import models


class PersonalRecoveryContact(models.Model):
    class Channel(models.TextChoices):
        EMAIL = 'email'
        SMS = 'sms'

    realm = models.CharField(max_length=63)
    stable_id = models.CharField(max_length=255)
    channel = models.CharField(max_length=5, choices=Channel.choices)
    encrypted_address = models.TextField()
    revision = models.UUIDField(default=uuid4, editable=False)
    verified_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=('realm', 'stable_id', 'channel'), name='control_recovery_contact_uniq',
            ),
        ]
