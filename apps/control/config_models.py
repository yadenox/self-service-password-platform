from uuid import uuid4

from django.conf import settings
from django.db import models


class BootstrapState(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="control_bootstrap_singleton")]


class ManagedConfigLock(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name="control_config_lock_singleton")]


class ManagedConfigDraft(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE)
    base_version = models.PositiveBigIntegerField()
    token = models.UUIDField(default=uuid4, editable=False)
    encrypted_overrides = models.TextField(editable=False)


class ManagedConfigVersion(models.Model):
    version = models.PositiveBigIntegerField(primary_key=True)
    previous_version = models.PositiveBigIntegerField()
    restored_from = models.PositiveBigIntegerField(null=True)
    actor_id = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    encrypted_overrides = models.TextField(editable=False)

    class Meta:
        ordering = ("-version",)
