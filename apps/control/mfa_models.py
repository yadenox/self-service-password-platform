from uuid import uuid4

from django.conf import settings
from django.db import models


class ConsoleMFA(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True)
    factor_epoch = models.UUIDField(default=uuid4, editable=False)
    session_epoch = models.UUIDField(default=uuid4, editable=False)
    encrypted_secret = models.TextField(blank=True, default='', editable=False)
    last_time_step = models.BigIntegerField(default=-1)
    recovery_digests = models.JSONField(default=list, editable=False)
    activation_digest = models.CharField(max_length=64, blank=True, default='', editable=False)
    activation_expires_at = models.DateTimeField(null=True, editable=False)
